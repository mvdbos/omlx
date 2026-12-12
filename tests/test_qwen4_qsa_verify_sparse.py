# SPDX-License-Identifier: Apache-2.0
"""Sparse target-verify QSA attention: parity, fallback, and routing gates.

Phase B of the MTP verify-forward attribution plan. The sparse arm must
reproduce the official dense-masked verify attention (same per-row selection
set + causal tail) within BF16 reduction-order tolerance, fail closed outside
the proven shape, and stay off by default.
"""

import math

import mlx.core as mx
import pytest

from omlx.patches import mlx_vlm_qwen4_exp_compat as compat

compat.apply_mlx_vlm_qwen4_exp_compat_patch()

import mlx_vlm.models.qwen4_exp.qsa_fast as qsa_fast  # noqa: E402
from mlx_vlm.models.qwen4_exp.language import (  # noqa: E402
    QSAKVCache,
    Qwen4ExpAttention,
)
from omlx.custom_kernels.glm_moe_dsa import fast as native_fast  # noqa: E402

_NATIVE = (
    native_fast.is_native_available()
    and native_fast.has_symbol("qwen4_qsa_sparse_gqa_attention")
    and native_fast.has_symbol("qwen4_qsa_indexer_scores")
    and native_fast.has_symbol("qwen4_qsa_topk_indices")
)


def _dense_masked_verify_reference(
    queries,
    keys,
    values,
    index_queries,
    pooled,
    q_offset,
    compress_ratio,
    token_budget,
    indexer_head_dim,
    scale,
):
    """Official-path semantics: per-row causal dense SDPA over the QSA mask.

    Mirrors the parent attention's per-row loop: row i attends keys
    [0 .. q_offset + i] with the row's selected blocks + causal tail unmasked.
    Returns [B, Hq, L, D].
    """
    batch, _, length, _ = queries.shape
    scores = qsa_fast._portable_indexer_scores(
        index_queries, pooled, indexer_head_dim
    )
    block_budget = token_budget // compress_ratio
    complete = (q_offset + mx.arange(length) + 1) // compress_ratio
    valid = mx.arange(pooled.shape[1])[None, None, :] < complete[None, :, None]
    scores = mx.where(valid, scores, mx.finfo(scores.dtype).min)
    ranked = mx.argpartition(scores, kth=-block_budget, axis=-1)[
        ..., -block_budget:
    ].astype(mx.int32)
    ranked = mx.sort(ranked, axis=-1)
    outputs = []
    for i in range(length):
        ki = q_offset + i + 1
        complete_i = (q_offset + i + 1) // compress_ratio
        selected_tokens = (
            ranked[0, i : i + 1, :, None] * compress_ratio
            + mx.arange(compress_ratio, dtype=mx.int32)
        ).reshape(-1)
        tail = mx.arange(
            complete_i * compress_ratio, ki, dtype=mx.int32
        )
        idx = mx.concatenate([selected_tokens, tail], axis=0)
        mask = mx.put_along_axis(
            mx.zeros((batch, 1, 1, ki), dtype=mx.bool_),
            idx.reshape(1, 1, 1, -1),
            mx.array(True),
            axis=-1,
        )
        out_i = mx.fast.scaled_dot_product_attention(
            queries[:, :, i : i + 1, :],
            keys[:, :, :ki, :],
            values[:, :, :ki, :],
            scale=scale,
            mask=mask,
        )
        outputs.append(out_i)
    return mx.concatenate(outputs, axis=2)


@pytest.mark.skipif(not _NATIVE, reason="native Qwen4 QSA kernels not built")
def test_verify_sparse_native_matches_dense_masked_reference():
    mx.random.seed(811)
    batch, hq, hkv, length, dim = 1, 24, 2, 3, 256
    key_len, q_offset = 2200, 2197
    compress_ratio, token_budget = 4, 2048
    indexer_head_dim = 128
    pooled_blocks = key_len // compress_ratio
    queries = mx.random.normal((batch, hq, length, dim)).astype(mx.bfloat16)
    keys = mx.random.normal((batch, hkv, key_len, dim)).astype(mx.bfloat16)
    values = mx.random.normal((batch, hkv, key_len, dim)).astype(mx.bfloat16)
    index_queries = mx.random.normal(
        (batch, length, 4, indexer_head_dim)
    ).astype(mx.bfloat16)
    pooled = mx.random.normal(
        (batch, pooled_blocks, indexer_head_dim)
    ).astype(mx.bfloat16)

    sparse = qsa_fast.contiguous_causal_gathered_qsa_verify(
        queries,
        keys,
        values,
        index_queries,
        pooled,
        num_query_heads=hq,
        num_key_value_heads=hkv,
        head_dim=dim,
        indexer_head_dim=indexer_head_dim,
        compress_ratio=compress_ratio,
        token_budget=token_budget,
        q_offset=q_offset,
    )  # [B, L, Hq, D]
    reference = _dense_masked_verify_reference(
        queries,
        keys,
        values,
        index_queries,
        pooled,
        q_offset,
        compress_ratio,
        token_budget,
        indexer_head_dim,
        dim**-0.5,
    ).transpose(0, 2, 1, 3)  # [B, L, Hq, D]
    mx.eval(sparse, reference)
    diff = mx.abs(sparse.astype(mx.float32) - reference.astype(mx.float32))
    assert float(mx.max(diff).item()) <= 5e-3


def test_verify_sparse_portable_fallback_matches_reference(monkeypatch):
    monkeypatch.setattr(qsa_fast, "_native_indexer_scores", lambda *a, **k: None)
    monkeypatch.setattr(qsa_fast, "_native_sparse_gqa_attention", lambda *a, **k: None)
    mx.random.seed(812)
    batch, hq, hkv, length, dim = 1, 4, 2, 3, 8
    key_len, q_offset = 32, 16
    compress_ratio, token_budget = 2, 8
    indexer_head_dim = 8
    pooled_blocks = key_len // compress_ratio
    queries = mx.random.normal((batch, hq, length, dim)).astype(mx.bfloat16)
    keys = mx.random.normal((batch, hkv, key_len, dim)).astype(mx.bfloat16)
    values = mx.random.normal((batch, hkv, key_len, dim)).astype(mx.bfloat16)
    index_queries = mx.random.normal(
        (batch, length, 2, indexer_head_dim)
    ).astype(mx.bfloat16)
    pooled = mx.random.normal(
        (batch, pooled_blocks, indexer_head_dim)
    ).astype(mx.bfloat16)

    sparse = qsa_fast.contiguous_causal_gathered_qsa_verify(
        queries,
        keys,
        values,
        index_queries,
        pooled,
        num_query_heads=hq,
        num_key_value_heads=hkv,
        head_dim=dim,
        indexer_head_dim=indexer_head_dim,
        compress_ratio=compress_ratio,
        token_budget=token_budget,
        q_offset=q_offset,
    )
    reference = _dense_masked_verify_reference(
        queries,
        keys,
        values,
        index_queries,
        pooled,
        q_offset,
        compress_ratio,
        token_budget,
        indexer_head_dim,
        dim**-0.5,
    ).transpose(0, 2, 1, 3)
    mx.eval(sparse, reference)
    diff = mx.abs(sparse.astype(mx.float32) - reference.astype(mx.float32))
    # BF16 D=8 fused-SDPA reference vs explicit FP32 math: reduction-order and
    # bf16-score drift of a few ULP. A selection error would be O(1).
    assert float(mx.max(diff).item()) <= 2e-2


def _verify_config():
    from mlx_vlm.models import qwen4_exp

    return qwen4_exp.TextConfig(
        model_type="qwen4_exp_text",
        hidden_size=32,
        num_hidden_layers=2,
        num_attention_heads=4,
        linear_num_value_heads=4,
        linear_num_key_heads=2,
        linear_key_head_dim=8,
        linear_value_head_dim=8,
        linear_conv_kernel_dim=3,
        num_experts=4,
        num_experts_per_tok=2,
        shared_expert_intermediate_size=16,
        moe_intermediate_size=16,
        rms_norm_eps=1e-6,
        vocab_size=64,
        num_key_value_heads=2,
        max_position_embeddings=128,
        hc_count=2,
        hc_lowrank=8,
        head_dim=8,
        layer_types=["linear_attention", "full_attention"],
        ple_layer_ids=[1],
        ple_embed_dim=32,
        ple_conv_kernel_size=3,
        ngram_size=3,
        heads_per_ngram=2,
        ngram_vocab_size_base=17,
        make_ngram_vocab_size_divisible_by=4,
        split_ngram_parts=4,
        indexer_n_heads=2,
        indexer_kv_heads=1,
        indexer_head_dim=8,
        indexer_budget=8,
        indexer_compress_ratio=2,
        eos_token_id=1,
        rope_parameters={
            "rope_type": "default",
            "mrope_section": [2, 1, 1],
            "rope_theta": 10_000,
            "partial_rotary_factor": 1.0,
        },
    )


def test_verify_sparse_routes_eligible_call(monkeypatch):
    """target_verify + batch-1 text + float QSA cache + offset >= budget
    must route to the sparse verify arm when the env gate is on."""
    monkeypatch.setenv("OMLX_QSA_SPARSE_VERIFY", "1")
    attention = Qwen4ExpAttention(_verify_config())
    mx.eval(attention.parameters())

    def boom(*args, **kwargs):
        raise AssertionError("sparse verify forward called")

    monkeypatch.setattr(Qwen4ExpAttention, "_sparse_verify_forward", boom)
    cache = QSAKVCache()
    cache.update_and_fetch(
        mx.zeros((1, 2, 8, 8), dtype=mx.float32),
        mx.zeros((1, 2, 8, 8), dtype=mx.float32),
    )
    x = mx.zeros((1, 2, 32), dtype=mx.float32)
    with pytest.raises(AssertionError, match="sparse verify forward called"):
        attention(x, mask="causal", cache=cache, target_verify=True)


def test_verify_sparse_fails_closed(monkeypatch):
    monkeypatch.setenv("OMLX_QSA_SPARSE_VERIFY", "1")
    attention = Qwen4ExpAttention(_verify_config())
    mx.eval(attention.parameters())

    def boom(*args, **kwargs):
        raise AssertionError("sparse verify forward must not run")

    monkeypatch.setattr(Qwen4ExpAttention, "_sparse_verify_forward", boom)

    # (1) target_verify=False must keep the official path (small cache so the
    #     gathered prefill crossover also stays off).
    cache = QSAKVCache()
    cache.update_and_fetch(
        mx.zeros((1, 2, 4, 8), dtype=mx.float32),
        mx.zeros((1, 2, 4, 8), dtype=mx.float32),
    )
    x = mx.zeros((1, 2, 32), dtype=mx.float32)
    out = attention(x, mask="causal", cache=cache, target_verify=False)
    mx.eval(out)
    assert out.shape == (1, 2, 32)

    # (2) batch > 1 is rejected by the gate itself (the singleton QSAKVCache
    #     cannot run a batched forward — batch requests use BatchQSAKVCache).
    x2 = mx.zeros((2, 2, 32), dtype=mx.float32)
    assert not attention._sparse_verify_eligible(
        x2, "causal", cache, None, None, True
    )

    # (3) 3-D MRoPE positions are rejected by the gate; the official path runs.
    out = attention(
        x,
        mask="causal",
        cache=cache,
        position_ids=mx.zeros((3, 1, 2), dtype=mx.int32),
        target_verify=True,
    )
    mx.eval(out)
    assert out.shape == (1, 2, 32)

    # (4) cache below the token budget is rejected by the gate (fresh cache —
    #     the forward in (3) grew the shared one past the budget).
    small_cache = QSAKVCache()
    small_cache.update_and_fetch(
        mx.zeros((1, 2, 4, 8), dtype=mx.float32),
        mx.zeros((1, 2, 4, 8), dtype=mx.float32),
    )
    assert not attention._sparse_verify_eligible(
        x, "causal", small_cache, None, None, True
    )


def test_verify_sparse_off_by_default(monkeypatch):
    """Without the env gate the official dense verify path must stay active."""
    monkeypatch.delenv("OMLX_QSA_SPARSE_VERIFY", raising=False)
    attention = Qwen4ExpAttention(_verify_config())
    mx.eval(attention.parameters())
    assert not attention._sparse_verify_eligible(
        mx.zeros((1, 2, 32), dtype=mx.float32),
        "causal",
        QSAKVCache(),
        None,
        None,
        True,
    )
