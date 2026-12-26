// Boothbridge
// © Benoit Saint-Moulin - 2026
// Version du fichier : 1.5.5
// Fonction du fichier : Native C++ core that lays out export.pdb pages and computes waveform bands, exposed as a C interface for ctypes.

// The only version of what it does: djapp/native.py loads it and the program does not run without it. Compiled for AVX, the floor of the program.
// The tests compare its outputs with recorded ones, byte for byte. Plain C interface for ctypes: no exception crosses it, the caller owns every buffer.

#include <algorithm>
#include <atomic>
#include <cmath>
#include <cstdint>
#include <cstdio>
#include <cstdlib>
#include <cstring>
#include <new>
#include <stdexcept>
#include <string>
#include <system_error>
#include <unordered_map>
#include <vector>

#include "hide.h"

#if defined(_WIN32)
#define BB_API extern "C" __declspec(dllexport)
#else
#define BB_API extern "C" __attribute__((visibility("default")))
#endif

// ============================================================
// Guards
// ============================================================

// What the code takes for granted, looked at in the library python compile_core.py --check makes for the tests: the line is
// said and the program stops there. Nothing of it is in the release
#ifdef NDEBUG
#define BB_CHECK(x) ((void)0)
#else
#define BB_CHECK(x) ((x) ? (void)0 : (std::fprintf(stderr, "BB_CHECK %s:%d %s\n", __FILE__, __LINE__, #x), std::fflush(stderr), std::abort()))
#endif

// What comes from outside (a pointer, a size, a file) is looked at in the release too: refused, and counted here. A
// count is an atomic, so any thread may add to it: the program reads them later (djapp/native.py) and writes the log
namespace guard {

enum Fault { ARGUMENT, MEMORY, THREAD, OTHER, MORE, FAULTS = 8 };
std::atomic<uint32_t> seen[FAULTS];

inline void note(Fault f) noexcept { seen[f].fetch_add(1, std::memory_order_relaxed); }

template <class R>
R refuse(R bad) noexcept {
    note(ARGUMENT);
    return bad;
}

// from a catch (...): what it was
void caught() noexcept {
    try {
        throw;
    } catch (const std::bad_alloc&) {
        note(MEMORY);
    } catch (const std::length_error&) {
        note(MEMORY);
    } catch (const std::system_error&) {
        note(THREAD);
    } catch (...) {
        note(OTHER);
    }
}

// an exception that leaves a C function or a thread closes the program without a word: it stops here
template <class R, class F>
R safe(R bad, F f) noexcept {
    try {
        return f();
    } catch (...) {
        caught();
        return bad;
    }
}

template <class F>
void safe(F f) noexcept {
    try {
        f();
    } catch (...) {
        caught();
    }
}

}  // namespace guard

// how many times each kind of guard has refused something, in the order of guard::Fault. Returns how many kinds there are
BB_API int32_t bb_faults(uint32_t* out, int32_t n) {
    for (int32_t i = 0; out && i < n && i < guard::FAULTS; i++) out[i] = guard::seen[i].load(std::memory_order_relaxed);
    return guard::FAULTS;
}

namespace {

// ============================================================
// Little endian writers
// ============================================================

inline void put16(uint8_t* b, size_t off, uint32_t v) {
    b[off] = uint8_t(v);
    b[off + 1] = uint8_t(v >> 8);
}

inline void put32(uint8_t* b, size_t off, uint32_t v) {
    b[off] = uint8_t(v);
    b[off + 1] = uint8_t(v >> 8);
    b[off + 2] = uint8_t(v >> 16);
    b[off + 3] = uint8_t(v >> 24);
}

// ============================================================
// DeviceSQL pages
// ============================================================

const uint32_t PAGE = 4096;
const uint32_t HEAD = 0x28;
const uint32_t HEAP = PAGE - HEAD;
const int N_TABLES = 20;
const uint32_t INDEX_SLOTS = (PAGE - HEAD - 40) / 4;

inline bool indexed(int kind) { return kind == 0 || kind == 19; }

// bytes taken at the page end by the row index: groups of 16 offsets plus two u16 masks
inline uint32_t index_size(uint32_t n) {
    uint32_t full = n / 16, rest = n % 16;
    return full * 36 + (rest ? 4 + 2 * rest : 0);
}

struct Row {
    const uint8_t* p;
    uint32_t len;
};

// consecutive rows of one data page
struct Chunk {
    uint32_t first, count;
};

bool pack_rows(const std::vector<Row>& rows, std::vector<Chunk>& pages) {
    uint32_t cur = 0, used = 0, start = 0;
    for (uint32_t i = 0; i < rows.size(); i++) {
        uint32_t len = rows[i].len;
        // the length alone first: near 4 GB the sum would come back to a small number
        if (len > HEAP || len + index_size(1) > HEAP) return false;
        if (cur && used + len + index_size(cur + 1) > HEAP) {
            pages.push_back({start, cur});
            start = i;
            cur = 0;
            used = 0;
        }
        cur++;
        used += len;
    }
    if (cur) pages.push_back({start, cur});
    return true;
}

void data_page(uint8_t* buf, uint32_t idx, uint32_t kind, uint32_t nxt, uint32_t seq,
               const Row* rows, uint32_t n, bool shift) {
    std::memset(buf, 0, PAGE);
    std::vector<uint32_t> offs(n);
    uint32_t pos = 0;
    for (uint32_t i = 0; i < n; i++) {
        BB_CHECK(pos + rows[i].len + index_size(n) <= HEAP);
        std::memcpy(buf + HEAD + pos, rows[i].p, rows[i].len);
        if (shift) put16(buf, HEAD + pos + 2, i * 0x20);
        offs[i] = pos;
        pos += rows[i].len;
    }
    // 0x20, 0x22 and each group's second mask: the rows the last write touched. rekordbox walks the groups from 0x22 / 16 until
    // it has cleared 0x20 bits, so the record must stay on the page. Every row up to 255, past that only the last one, as rekordbox
    // writes them (rbxport #349): rekordbox 6.8.6 crashed on a key that named them all
    bool last_only = n > 255;
    for (uint32_t g = 0; g < n; g += 16) {
        uint32_t base = PAGE - (g / 16) * 36;
        uint32_t cnt = n - g < 16 ? n - g : 16;
        uint32_t mask = (1u << cnt) - 1;
        uint32_t touched = mask;
        if (last_only) touched = g + cnt == n ? 1u << (cnt - 1) : 0;
        put16(buf, base - 4, mask);
        put16(buf, base - 2, touched);
        for (uint32_t k = 0; k < cnt; k++) put16(buf, base - 6 - 2 * k, offs[g + k]);
    }
    uint32_t packed = n | (n << 13);
    put32(buf, 0, 0);
    put32(buf, 4, idx);
    put32(buf, 8, kind);
    put32(buf, 12, nxt);
    put32(buf, 16, seq);
    put32(buf, 20, 0);
    buf[0x18] = uint8_t(packed);
    buf[0x19] = uint8_t(packed >> 8);
    buf[0x1a] = uint8_t(packed >> 16);
    buf[0x1b] = indexed(int(kind)) ? 0x34 : 0x24;
    put16(buf, 0x1c, HEAP - pos - index_size(n));
    put16(buf, 0x1e, pos);
    put16(buf, 0x20, last_only ? 1 : n);
    put16(buf, 0x22, last_only ? n - 1 : 0);
    put16(buf, 0x24, 0);
    put16(buf, 0x26, 0);
}

void index_page(uint8_t* buf, uint32_t idx, uint32_t kind, uint32_t nxt, uint32_t seq,
                const std::vector<uint32_t>& entries_in) {
    // a big table has more data pages than slots, the players find them through the
    // page chain anyway, so the list stops when the page is full
    uint32_t n = entries_in.size() < INDEX_SLOTS ? uint32_t(entries_in.size()) : INDEX_SLOTS;
    std::memset(buf, 0, PAGE);
    put32(buf, 0, 0);
    put32(buf, 4, idx);
    put32(buf, 8, kind);
    put32(buf, 12, nxt);
    put32(buf, 16, seq);
    buf[0x1b] = 0x64;
    put16(buf, 0x1c, 0);
    put16(buf, 0x1e, 0);
    put16(buf, 0x20, K32(0x1FFF));
    put16(buf, 0x22, K32(0x1FFF));
    put16(buf, 0x24, INDEX_SLOTS);
    put16(buf, 0x26, n ? 1 : 0);
    put32(buf, HEAD, idx);
    put32(buf, HEAD + 4, nxt);
    put32(buf, HEAD + 8, K32(0x03FFFFFF));
    put32(buf, HEAD + 12, 0);
    put16(buf, HEAD + 16, n);
    put16(buf, HEAD + 18, K32(0x1FFF));
    uint32_t pos = HEAD + 20;
    for (uint32_t i = 0; i < n; i++, pos += 4) put32(buf, pos, entries_in[i]);
    while (pos < PAGE - 20) {
        put32(buf, pos, K32(0x1FFFFFF8u));
        pos += 4;
    }
}

}  // namespace

// ============================================================
// export.pdb
// ============================================================

namespace {

// One table as the builder sees it: row pointers or a finished static page.
struct Source {
    std::vector<Row> rows;
    const uint8_t* stat = nullptr;
    bool shifted = false;
};

// Writes the file to out when cap is big enough. Returns its size, 0 when a row does not
// fit in a page.
int64_t build_file(const std::vector<Source>& src, uint8_t* out, int64_t cap) {
    struct Table {
        bool has = false, is_static = false;
        std::vector<Chunk> pages;
        std::vector<uint32_t> numbers;
    };
    std::vector<Table> tab(N_TABLES);
    for (int t = 0; t < N_TABLES; t++) {
        Table& T = tab[t];
        if (src[t].stat) {
            T.has = T.is_static = true;
            T.numbers.push_back(2 + 2 * t);
            continue;
        }
        if (src[t].rows.empty()) continue;
        if (!pack_rows(src[t].rows, T.pages)) return 0;
        T.has = true;
        T.numbers.push_back(2 + 2 * t);
    }

    uint32_t last = 2 * N_TABLES;
    for (int t = 0; t < N_TABLES; t++) {
        Table& T = tab[t];
        if (!T.has || T.is_static) continue;
        for (size_t i = 1; i < T.pages.size(); i++) T.numbers.push_back(++last);
    }

    uint32_t nxt_free = last + 1;
    uint32_t empty_cand[N_TABLES];
    for (int t = 0; t < N_TABLES; t++) {
        if (tab[t].has) empty_cand[t] = nxt_free++;
        else empty_cand[t] = 2 + 2 * t;
    }

    int64_t total = int64_t(last + 1) * PAGE;
    if (!out || cap < total) return total;
    std::memset(out, 0, size_t(total));

    uint32_t seq = 1;
    for (int t = 0; t < N_TABLES; t++) {
        Table& T = tab[t];
        if (!T.has) continue;
        size_t count = T.is_static ? 1 : T.pages.size();
        for (size_t i = 0; i < count; i++) {
            seq++;
            uint32_t follow = i + 1 < T.numbers.size() ? T.numbers[i + 1] : empty_cand[t];
            uint8_t* dst = out + size_t(T.numbers[i]) * PAGE;
            BB_CHECK(T.numbers[i] <= last);
            if (T.is_static) {
                std::memcpy(dst, src[t].stat, PAGE);
                put32(dst, 0x04, T.numbers[i]);
                put32(dst, 0x0c, follow);
                put32(dst, 0x10, seq);
            } else {
                data_page(dst, T.numbers[i], uint32_t(t), follow, seq, &src[t].rows[T.pages[i].first],
                          T.pages[i].count, src[t].shifted);
            }
        }
    }

    for (int t = 0; t < N_TABLES; t++) {
        std::vector<uint32_t> entries;
        if (indexed(t) && tab[t].has)
            for (uint32_t n : tab[t].numbers) entries.push_back(n << 3);
        uint32_t s = entries.empty() ? 1 : seq + 1;
        index_page(out + size_t(1 + 2 * t) * PAGE, 1 + 2 * t, uint32_t(t), 2 + 2 * t, s, entries);
    }
    seq += 2;

    uint8_t* head = out;
    put32(head, 0, 0);
    put32(head, 4, PAGE);
    put32(head, 8, N_TABLES);
    put32(head, 12, nxt_free);
    put32(head, 16, 5);
    put32(head, 20, seq);
    put32(head, 24, 0);
    for (int t = 0; t < N_TABLES; t++) {
        uint32_t lastpg = tab[t].has ? tab[t].numbers.back() : uint32_t(1 + 2 * t);
        put32(head, 28 + 16 * t, uint32_t(t));
        put32(head, 32 + 16 * t, empty_cand[t]);
        put32(head, 36 + 16 * t, uint32_t(1 + 2 * t));
        put32(head, 40 + 16 * t, lastpg);
    }
    return total;
}

}  // namespace

// Per table t (0..19): rows[t], lens[t] and counts[t] are the row blobs back to back and their lengths.
// stat[t] is a finished 4096 byte data page or null, shifted[t] is non zero for tables with the 0x20 stride.
// Writes the file to out when cap is big enough. Returns its size, 0 when a row does not fit in a page.
BB_API int64_t bb_pdb_build(const uint8_t* const* rows, const uint32_t* const* lens,
                            const uint32_t* counts, const uint8_t* const* stat,
                            const uint8_t* shifted, uint8_t* out, int64_t cap) {
    if (!rows || !lens || !counts || !stat || !shifted) return guard::refuse<int64_t>(0);
    return guard::safe<int64_t>(0, [&]() -> int64_t {
        std::vector<Source> src(N_TABLES);
        for (int t = 0; t < N_TABLES; t++) {
            src[t].stat = stat[t];
            src[t].shifted = shifted[t] != 0;
            if (stat[t] || !counts[t]) continue;
            if (!rows[t] || !lens[t]) return guard::refuse<int64_t>(0);
            const uint8_t* p = rows[t];
            for (uint32_t i = 0; i < counts[t]; i++) {
                src[t].rows.push_back({p, lens[t][i]});
                p += lens[t][i];
            }
        }
        return build_file(src, out, cap);
    });
}

// One data page of table `kind` from n finished rows, written as build_file writes them: rows holds the rows back to back, lens
// their lengths. The page number, the next page and the sequence are the caller's. Returns the page size, 0 when the rows do not fit one page.
BB_API int64_t bb_page(uint32_t idx, uint32_t kind, uint32_t nxt, uint32_t seq, const uint8_t* rows,
                       const uint32_t* lens, uint32_t n, uint8_t shifted, uint8_t* out) {
    if (!out || kind >= uint32_t(N_TABLES) || n > HEAP || (n && (!rows || !lens))) return guard::refuse<int64_t>(0);
    return guard::safe<int64_t>(0, [&]() -> int64_t {
        std::vector<Row> list;
        uint64_t used = 0;
        const uint8_t* p = rows;
        for (uint32_t i = 0; i < n; i++) {
            list.push_back({p, lens[i]});
            p += lens[i];
            used += lens[i];
        }
        if (used + index_size(n) > HEAP) return 0;
        data_page(out, idx, kind, nxt, seq, list.data(), n, shifted != 0);
        return PAGE;
    });
}

#include "rows.inc"
#include "anlz.inc"
#include "anlz_build.inc"

// ============================================================
// Waveform bands
// ============================================================

// Mono and 1/FOLD rate in one pass: the sum of w consecutive samples, in the same order
// and in float precision, then times 1/w. Returns the sample count.
BB_API int64_t bb_fold(const float* y, int64_t len, int32_t w, float* out) {
    if (w <= 0 || len < w) return 0;
    if (!y || !out) return guard::refuse<int64_t>(0);
    int64_t n = len / w;
    float inv = float(1.0 / w);
    for (int64_t i = 0; i < n; i++) {
        const float* a = y + i * w;
        float s = a[0];
        for (int32_t k = 1; k < w; k++) s += a[k];
        out[i] = s * inv;
    }
    return n;
}

namespace {

// second order section, direct form II transposed, the layout scipy.signal.sosfilt uses
struct Biquad {
    double b0, b1, b2, a1, a2, z0 = 0, z1 = 0;
    explicit Biquad(const double* s) : b0(s[0]), b1(s[1]), b2(s[2]), a1(s[4]), a2(s[5]) {}
    inline double run(double x) {
        double y = b0 * x + z0;
        z0 = b1 * x - a1 * y + z1;
        z1 = b2 * x - a2 * y;
        return y;
    }
};

}  // namespace

// Peak |value| of the low, mid and high band per column, normalised on the loudest of the three.
// y: mono signal; lo / hi: one section each (b0 b1 b2 a0 a1 a2). Column c covers samples [c*len/cols, (c+1)*len/cols), an even pace over the signal.
// Dropping the tail (len // cols per column) made a 44.1 kHz waveform 0.68 percent slow. Returns 0 when the arguments cannot work.
BB_API int32_t bb_bands(const float* y, int64_t len, const double* lo, const double* hi,
                        int64_t cols, float* out_lo, float* out_mid, float* out_high) {
    // c * len stays far inside 64 bits: len is a count of samples in memory, cols under 2^31
    if (cols <= 0 || len < cols || cols > INT32_MAX) return 0;
    if (!y || !lo || !hi || !out_lo || !out_mid || !out_high) return guard::refuse<int32_t>(0);
    Biquad f_lo(lo), f_hi(hi);
    float top = 0.0f;
    for (int64_t c = 0; c < cols; c++) {
        float pl = 0, pm = 0, ph = 0;
        for (int64_t i = c * len / cols, e = (c + 1) * len / cols; i < e; i++) {
            float x = y[i];
            float l = float(f_lo.run(double(x)));
            float h = float(f_hi.run(double(x)));
            float m = x - l - h;
            float al = std::fabs(l), am = std::fabs(m), ah = std::fabs(h);
            if (al > pl) pl = al;
            if (am > pm) pm = am;
            if (ah > ph) ph = ah;
        }
        out_lo[c] = pl;
        out_mid[c] = pm;
        out_high[c] = ph;
        if (pl > top) top = pl;
        if (pm > top) top = pm;
        if (ph > top) top = ph;
    }
    if (top == 0.0f) top = 1.0f;
    for (int64_t c = 0; c < cols; c++) {
        float a = out_lo[c] / top, b = out_mid[c] / top, d = out_high[c] / top;
        out_lo[c] = a > 1.0f ? 1.0f : a;
        out_mid[c] = b > 1.0f ? 1.0f : b;
        out_high[c] = d > 1.0f ? 1.0f : d;
    }
    return 1;
}

// ============================================================
// Tempo: phase histograms
// ============================================================

namespace {

// The weights of every frame added to the bin its phase falls in, for four candidate tempos at once: the four chains of additions do not wait on each other.
// Every bin takes its frames in the order of the frames, as numpy.bincount does, so the sums are the same to the last bit.
template <int B>
void phase_four(const double* flux, int64_t n, int bits, int bins, const int64_t* step, double* const* out) {
    const int64_t s0 = step[0], s1 = step[1], s2 = step[2], s3 = step[3];
    double *o0 = out[0], *o1 = out[1], *o2 = out[2], *o3 = out[3];
    for (int64_t i = 0; i < n; i++) {
        double f = flux[i];
        if (B > 0) {
            o0[(i * s0 >> bits) % B] += f;
            o1[(i * s1 >> bits) % B] += f;
            o2[(i * s2 >> bits) % B] += f;
            o3[(i * s3 >> bits) % B] += f;
        } else {
            o0[(i * s0 >> bits) % bins] += f;
            o1[(i * s1 >> bits) % bins] += f;
            o2[(i * s2 >> bits) % bins] += f;
            o3[(i * s3 >> bits) % bins] += f;
        }
    }
}

}  // namespace

// out: k histograms of `bins` doubles, zeroed here. step[c]: the phase step of candidate c in 1 / 2^bits of a bin, given by the caller.
// The product frame * step must stay inside 63 bits (the caller picked bits for it): checked, 0 when it does not. Returns 1.
BB_API int32_t bb_phase_hist(const double* flux, int64_t n, int32_t bits, int32_t bins, const int64_t* step, int64_t k, double* out) {
    if (n < 0 || k < 0 || bins <= 0 || bits < 0 || bits > 62) return 0;
    if ((n && !flux) || (k && (!step || !out)) || k > INT64_MAX / 8 / bins) return guard::refuse<int32_t>(0);
    for (int64_t c = 0; c < k; c++)
        if (step[c] < 0 || (n > 0 && step[c] > INT64_MAX / n)) return 0;
    std::fill(out, out + k * bins, 0.0);
    return guard::safe<int32_t>(0, [&]() -> int32_t {
        std::vector<double> spare(static_cast<size_t>(bins));
        for (int64_t c = 0; c < k; c += 4) {
            int64_t st[4];
            double* o[4];
            for (int j = 0; j < 4; j++) {
                bool real = c + j < k;
                st[j] = real ? step[c + j] : 0;
                if (real) {
                    o[j] = out + (c + j) * bins;
                } else {
                    std::fill(spare.begin(), spare.end(), 0.0);
                    o[j] = spare.data();
                }
            }
            if (bins == 96)
                phase_four<96>(flux, n, bits, bins, st, o);
            else
                phase_four<0>(flux, n, bits, bins, st, o);
        }
        return 1;
    });
}

// functions a tree can add to the core in a file of its own
#if __has_include("extra.inc")
#include "extra.inc"
#endif

BB_API int32_t bb_version() { return 7; }
