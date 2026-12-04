// SPDX-License-Identifier: GPL-3.0+
//
// Compare both packed triangle-strip kernels on the target CPU.
// adb push gt4gs_vertex_self_copy_test /data/local/tmp/
// adb shell /data/local/tmp/gt4gs_vertex_self_copy_test

#include "GS/GSVertexKickKernel.h"

#include <array>
#include <cstdio>
#include <cstring>

namespace
{
constexpr u32 kInitialTail = 3;
constexpr std::size_t kVertexCapacity = GSVertexKickKernel::kChunkVertices + 32;
constexpr auto kLayout = GSVertexKernels::PackedLayout::TripleXYZF2;
using PackedRecords = std::array<GIFPackedReg, 3 * GSVertexKickKernel::kChunkVertices>;

struct State
{
  alignas(32) std::array<GSVertex, kVertexCapacity> vertices{};
  std::array<u16, 3 * kVertexCapacity> indices{};
  alignas(16) std::array<u64, GSVertexKickKernel::kChunkVertices> xyp{}, meta{};
  GSBackQueue::VertexBuff vertex{};
  GSBackQueue::IndexBuff index{};
  GSVertex last{};
  GSVector4i rect{}, native_rect{};
  u32 accumulated{};

  State()
  {
    vertex.buff = vertices.data();
    vertex.maxcount = vertices.size();
    vertex.head = 1;
    vertex.tail = vertex.next = kInitialTail;
    vertex.xy_tail = kInitialTail;
    vertex.kick_ring[2] = {128ull | (64ull << 32), 8ull | (4ull << 28)};
    index.buff = indices.data();
    index.tail = 3;
  }
};

void FillRecords(PackedRecords& records, u32 count, u32 seed)
{
  for (u32 i = 0; i < count; ++i)
  {
    auto& stq = records[3 * i];
    auto& rgba = records[3 * i + 1];
    auto& xyzf = records[3 * i + 2];
    stq.U32[0] = 0x3f800000 + i * 1024;
    stq.U32[1] = 0x3f800000 + i * 4096;
    stq.U32[2] = 0x3f800000;
    rgba.U32[0] = i;
    xyzf.U32[0] = 200 + 17 * i;
    xyzf.U32[1] = 252 + 32 * (i % 2);
    xyzf.U32[2] = (i + seed) * 21;
    // Consecutive rejects force later compaction. Interspersed rejects also
    // cover strips that continue without compacting.
    const bool reject = (seed % 2 && i < 4) || (seed % 7 && (i + seed) % (2 + seed % 19) == 0);
    xyzf.U32[3] = reject ? 0x8000u : 0;
  }
}

template<bool skip_self_copy>
void Run(State& state, const PackedRecords& records, u32 count, u32 seed)
{
  GSVertexKickKernel::Invariants inv{};
  inv.xyof = GSVector4i::zero();
  const int shift = seed & 4 ? 3 : 4;
  inv.grid = GSVertexKernels::MakeCullGrid(shift, shift);
  inv.bounds = {-2048, -2048, 2048, 2048};
  inv.shade = 5;
  inv.clamp_enabled = (seed & 1) != 0;
  inv.clamp_keep = GSVector4i(-1, -1, 0xffffff, -1);
  inv.clamp_shifted = GSVector4i(0, 0, -0x1000000, 0);
  inv.track_native_rect = (seed & 2) != 0;
  inv.last_out = &state.last;

  if (seed & 8)
  {
    // Seed an accumulator for a strip that began before this chunk.
    GSVertexKernels::FmmAccReset(state.vertex.fmm_acc, true, false);
    for (u32 i = 0; i < kInitialTail; ++i)
    {
      const GSVertex& vertex = state.vertices[i];
      GSVertexKernels::FmmAccumVertex(state.vertex.fmm_acc, GSVector4i(vertex.m[0]),
                                    GSVector4i(vertex.m[1]), true, false, true);
    }
    state.vertex.fmm_watermark = kInitialTail;
    state.vertex.fmm_valid = true;
  }
  state.rect = GSVertexKickKernel::RunChunk<GS_TRIANGLESTRIP, kLayout, skip_self_copy>(
      records.data(), count, &state.vertex, &state.index, state.xyp.data(), state.meta.data(),
      inv, &state.accumulated, &state.native_rect);
}

template<typename T>
bool SameBytes(const T& a, const T& b)
{
  return std::memcmp(&a, &b, sizeof(T)) == 0;
}

bool Matches(const State& a, const State& b)
{
  return a.vertex.head == b.vertex.head && a.vertex.tail == b.vertex.tail &&
         a.vertex.next == b.vertex.next && a.vertex.xy_tail == b.vertex.xy_tail &&
         a.vertex.fmm_watermark == b.vertex.fmm_watermark && a.vertex.fmm_valid == b.vertex.fmm_valid &&
         a.index.tail == b.index.tail && a.accumulated == b.accumulated &&
         SameBytes(a.vertices, b.vertices) && SameBytes(a.indices, b.indices) &&
         SameBytes(a.last, b.last) && a.rect.eq(b.rect) && a.native_rect.eq(b.native_rect) &&
         SameBytes(a.vertex.xy, b.vertex.xy) && SameBytes(a.vertex.kick_ring, b.vertex.kick_ring) &&
         SameBytes(a.vertex.fmm_acc, b.vertex.fmm_acc);
}
} // namespace

int main()
{
  constexpr std::array lengths{1u, 2u, 3u, 4u, 5u, 9u, 31u, 127u, 128u};
  PackedRecords records{};
  unsigned cases = 0, compacted = 0;
  for (u32 seed = 0; seed < 256; ++seed)
  {
    for (const u32 count : lengths)
    {
      FillRecords(records, count, seed);
      State baseline, candidate;
      Run<false>(baseline, records, count, seed);
      Run<true>(candidate, records, count, seed);
      if (!Matches(baseline, candidate))
      {
        std::fprintf(stderr, "Mismatch for seed %u, %u vertices\n", seed, count);
        return 1;
      }
      compacted += baseline.vertex.tail < kInitialTail + count;
      ++cases;
    }
  }
  std::printf("%u exact cases, %u compacted\n", cases, compacted);
  return compacted == 0;
}
