#include "kernels.h"
#include <algorithm>
#include <cmath>
#include <limits>
#include <numbers>

namespace {
constexpr double radians = std::numbers::pi / 180.0;
constexpr double degrees = 180.0 / std::numbers::pi;

double square(double v) { return v * v; }

double chroma_weight(double c) {
    double c7 = square(square(c)) * square(c) * c;
    return std::sqrt(c7 / (c7 + 6103515625.0)); // 25^7
}

double hue(double a, double b) {
    double h = std::atan2(b, a) * degrees;
    return h < 0 ? h + 360 : h;
}

double chroma(const double *lab) { return std::sqrt(square(lab[1]) + square(lab[2])); }

// CIEDE2000, unit parametric factors. Keep neutral colors and the inclusive
// 180 degree boundary separate from the wraparound branch.
double delta_e00(const double *x, const double *y, double cx, double cy) {
    double factor = 1 + 0.5 * (1 - chroma_weight((cx + cy) / 2));
    double a1 = x[1] * factor, a2 = y[1] * factor;
    double c1 = std::sqrt(square(a1) + square(x[2]));
    double c2 = std::sqrt(square(a2) + square(y[2]));
    double h1 = hue(a1, x[2]), h2 = hue(a2, y[2]);
    double dh = h2 - h1, h = (h1 + h2) / 2;
    if (c1 * c2 == 0) {
        dh = 0;
        h = h1 + h2;
    } else if (std::abs(dh) > 180) {
        dh += dh > 0 ? -360 : 360;
        h += h < 180 ? 180 : -180;
    }
    double t = 1 - 0.17 * std::cos((h - 30) * radians) + 0.24 * std::cos(2 * h * radians) +
               0.32 * std::cos((3 * h + 6) * radians) - 0.20 * std::cos((4 * h - 63) * radians);
    double l2 = square((x[0] + y[0]) / 2 - 50);
    double c = (c1 + c2) / 2;
    double angle = 30 * std::exp(-square((h - 275) / 25));
    double rotation = -std::sin(2 * angle * radians) * (2 * chroma_weight(c));
    double dl = (y[0] - x[0]) / (1 + 0.015 * l2 / std::sqrt(20 + l2));
    double dc = (c2 - c1) / (1 + 0.045 * c);
    double hue_term = 2 * std::sqrt(c1 * c2) * std::sin((dh / 2) * radians) / (1 + 0.015 * c * t);
    return std::sqrt(square(dl) + square(dc) + square(hue_term) + rotation * dc * hue_term);
}

nb::tuple search_exact(Input<double, 2> targets, Input<double, 2> candidates,
                       Input<int16_t, 1> counts, Input<bool, 1> reachable, int minimum,
                       int maximum) {
    const size_t rows = targets.shape(0), n = candidates.shape(0);
    if (minimum < 5 || maximum > 30 || minimum > maximum)
        throw std::invalid_argument("Expected 5 <= minimum <= maximum <= 30");
    if (targets.shape(1) != 3 || candidates.shape(1) != 3 || !n || counts.shape(0) != n ||
        reachable.shape(0) != n)
        throw std::invalid_argument(
            "Expected Lab triples and one layer count and flag per candidate");
    const size_t caps = maximum - minimum + 1;
    std::vector<int64_t> indices;
    std::vector<double> values, fixed;
    {
        nb::gil_scoped_release release;
        constexpr double inf = std::numeric_limits<double>::infinity();
        indices.assign(rows * caps, -1);
        values.assign(rows * caps, inf);
        fixed.assign(rows, inf);
        std::vector<double> chromas(n);
        for (size_t j = 0; j < n; ++j)
            chromas[j] = chroma(candidates.data() + 3 * j);
        for (size_t i = 0; i < rows; ++i) {
            const double *x = targets.data() + 3 * i;
            const double cx = chroma(x);
            auto *best = values.data() + i * caps;
            auto *ids = indices.data() + i * caps;
            // Scan in catalog order. A strict improvement retains the first tie
            // within each layer. Fixed-max reachability is independent of caps.
            for (size_t j = 0; j < n; ++j) {
                const double d = delta_e00(x, candidates.data() + 3 * j, cx, chromas[j]);
                size_t k = std::max(0, counts.data()[j] - minimum);
                if (k < caps && d < best[k]) {
                    best[k] = d;
                    ids[k] = static_cast<int64_t>(j);
                }
                if (reachable.data()[j] && d < fixed[i]) fixed[i] = d;
            }
            // Prefix minima turn exact layer buckets into inclusive frontiers.
            for (size_t k = 1; k < caps; ++k) {
                if (best[k - 1] < best[k] || (best[k - 1] == best[k] && ids[k - 1] < ids[k])) {
                    best[k] = best[k - 1];
                    ids[k] = ids[k - 1];
                }
            }
        }
    }
    return nb::make_tuple(output<int64_t>(std::move(indices), {rows, caps}),
                          output<double>(std::move(values), {rows, caps}),
                          output<double>(std::move(fixed), {rows}));
}
} // namespace

void bind_material(nb::module_ &m) {
    m.def("search_exact", &search_exact, "targets"_a.noconvert(), "candidates"_a.noconvert(),
          "counts"_a.noconvert(), "reachable"_a.noconvert(), "minimum"_a, "maximum"_a);
}
