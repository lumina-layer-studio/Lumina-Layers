#include "kernels.h"
#include <algorithm>
#include <limits>
#include <numeric>

namespace {
using Point = std::array<int32_t, 3>;
using Exact = std::array<int64_t, 3>;
using Face = std::array<uint32_t, 3>;
using Rectangle = std::array<int32_t, 4>;
using Range = std::array<int64_t, 4>;

int dimension(size_t n) {
    if (n > INT32_MAX / 2)
        throw std::invalid_argument("Doubled component coordinate exceeds int32");
    return static_cast<int>(n);
}

// Consume a scratch plane. Extending the entire first run before advancing
// the row preserves the reference partition, including the patch order.
template <class Emit> void rectangles(std::vector<uint8_t> &mask, int w, int h, Emit emit) {
    for (int y = 0; y < h; ++y) {
        auto row = mask.data() + size_t(y) * w;
        for (int x = 0; x < w;) {
            if (!row[x]) {
                ++x;
                continue;
            }
            int end = x + 1, bottom = y + 1;
            while (end < w && row[end])
                ++end;
            while (bottom < h) {
                auto next = mask.data() + size_t(bottom) * w;
                if (std::find(next + x, next + end, 0) != next + end) break;
                std::fill(next + x, next + end, 0);
                ++bottom;
            }
            emit(x, y, end, bottom);
            x = end;
        }
    }
}

auto merge_boolean_rectangles(Input<bool, 2> mask) {
    std::vector<Rectangle> result;
    {
        nb::gil_scoped_release release;
        int w = dimension(mask.shape(1)), h = dimension(mask.shape(0));
        if (w && h) {
            std::vector<uint8_t> scratch(mask.data(), mask.data() + mask.size());
            rectangles(scratch, w, h,
                       [&](int x, int y, int r, int b) { result.push_back({x, y, r, b}); });
        }
    }
    return output<int32_t>(std::move(result), {result.size(), 4});
}

struct Patch {
    Point corners[4];
    int axis, sign;
};

struct Component {
    const bool *mask;
    Point size;
    bool contains(Point p) const {
        for (int a = 0; a < 3; ++a)
            if (p[a] < 0 || p[a] >= size[a]) return false;
        return mask[(size_t(p[2]) * size[1] + p[1]) * size[0] + p[0]];
    }

    std::vector<Patch> patches(int64_t &exposed) const {
        std::vector<Patch> result;
        const size_t stride[] = {1, size_t(size[0]), size_t(size[0]) * size[1]};
        for (int a = 0; a < 3; ++a) {
            const int u = a == 0 ? 1 : 0, v = a == 2 ? 1 : 2;
            std::vector<uint8_t> plane(size_t(size[u]) * size[v]);
            for (int sign : {-1, 1}) {
                const bool reverse = (sign < 0) != (a == 1);
                for (int i = 0; i < size[a]; ++i) {
                    const bool boundary = i + sign < 0 || i + sign >= size[a];
                    size_t count = 0;
                    for (int y = 0; y < size[v]; ++y) {
                        const bool *row = mask + i * stride[a] + y * stride[v];
                        const bool *neighbor =
                            boundary ? nullptr : row + sign * ptrdiff_t(stride[a]);
                        auto dst = plane.data() + size_t(y) * size[u];
                        for (int x = 0; x < size[u]; ++x) {
                            size_t col = x * stride[u];
                            dst[x] = row[col] && (!neighbor || !neighbor[col]);
                            count += dst[x];
                        }
                    }
                    if (!count) continue;
                    exposed += count;
                    rectangles(plane, size[u], size[v],
                               [&](int left, int top, int right, int bottom) {
                                   Patch patch{};
                                   patch.axis = a;
                                   patch.sign = sign;
                                   for (int j = 0; j < 4; ++j) {
                                       auto &p = patch.corners[reverse ? 3 - j : j];
                                       p[a] = i + (sign > 0);
                                       p[u] = (j == 1 || j == 2) ? right : left;
                                       p[v] = j >= 2 ? bottom : top;
                                   }
                                   result.push_back(patch);
                               });
                }
            }
        }
        if (result.empty()) throw std::invalid_argument("Component has no exposed patches");
        return result;
    }
};

// A rank identifies a coordinate along one sparse lattice line. Consecutive
// ranks delimit a segment shared by either two or four patch edges.
struct Edge {
    uint32_t start, stop;
    int axis;
};
struct Segment {
    uint32_t edges[4]{};
    unsigned count = 0;
};
struct Endpoint {
    uint64_t line;
    int coordinate;
    uint32_t edge;
    bool first;
};

struct Boundary {
    std::vector<Edge> edges;
    std::vector<int> coordinates;
    std::vector<Segment> segments;

    explicit Boundary(const std::vector<Patch> &patches) {
        if (patches.size() > UINT32_MAX / 4) throw std::invalid_argument("Too many patch edges");
        edges.resize(patches.size() * 4);
        std::vector<Endpoint> points;
        for (int a = 0; a < 3; ++a) {
            points.clear();
            for (uint32_t e = 0; e < edges.size(); ++e) {
                const auto &p = patches[e / 4];
                auto &x = p.corners[e % 4];
                auto &y = p.corners[(e + 1) % 4];
                if (x[a] == y[a]) continue;
                uint64_t line = (uint64_t(x[(a + 1) % 3]) << 32) | uint32_t(x[(a + 2) % 3]);
                points.push_back({line, x[a], e, true});
                points.push_back({line, y[a], e, false});
                edges[e].axis = a;
            }
            std::sort(points.begin(), points.end(), [](auto &x, auto &y) {
                return x.line != y.line ? x.line < y.line : x.coordinate < y.coordinate;
            });
            uint64_t last = UINT64_MAX;
            for (const auto &p : points) {
                if (last != p.line || coordinates.back() != p.coordinate) {
                    if (coordinates.size() == UINT32_MAX)
                        throw std::invalid_argument("Too many endpoints");
                    coordinates.push_back(p.coordinate);
                    last = p.line;
                }
                auto &edge = edges[p.edge];
                (p.first ? edge.start : edge.stop) = uint32_t(coordinates.size() - 1);
            }
        }
        segments.resize(coordinates.size());
        for (uint32_t e = 0; e < edges.size(); ++e) {
            auto [start, stop, axis] = edges[e];
            for (auto r = std::min(start, stop); r < std::max(start, stop); ++r) {
                auto &segment = segments[r];
                if (segment.count == 4)
                    throw std::invalid_argument("Unsupported boundary incidence");
                segment.edges[segment.count++] = e;
            }
        }
    }
};

struct Vertices {
    std::vector<uint32_t> parent;
    explicit Vertices(size_t n) : parent(n) { std::iota(parent.begin(), parent.end(), 0u); }
    uint32_t find(uint32_t id) {
        while (parent[id] != id) {
            parent[id] = parent[parent[id]];
            id = parent[id];
        }
        return id;
    }
    void join(uint32_t a, uint32_t b) {
        a = find(a);
        b = find(b);
        // The first token in traversal order owns the vertex index.
        parent[std::max(a, b)] = std::min(a, b);
    }
};

// Match orthogonal faces bordering the same occupied voxel. Never weld
// tokens merely because they coincide at a pinched edge or corner.
bool same_voxel(const Component &component, Point low, const Patch &a, const Patch &b) {
    if (a.axis == b.axis) return false;
    low[a.axis] -= a.sign > 0;
    low[b.axis] -= b.sign > 0;
    return component.contains(low);
}

struct Topology {
    std::vector<Point> vertices;
    std::vector<Face> faces;
    int64_t normalized = 0;

    bool build(const Component &component, const std::vector<Patch> &patches,
               const Boundary &boundary, bool normalize) {
        const auto &edges = boundary.edges;
        const auto &coords = boundary.coordinates;
        std::vector<uint32_t> offsets(edges.size() + 1);
        // Store token positions for the start of each segment in the original
        // edge direction. The end wraps back to the first token of the patch.
        std::vector<std::array<uint32_t, 4>> starts(boundary.segments.size());
        std::vector<Point> tokens;
        tokens.reserve(edges.size());
        for (uint32_t e = 0; e < edges.size(); ++e) {
            auto [from, to, axis] = edges[e];
            Point point = patches[e / 4].corners[e % 4];
            for (int &value : point)
                value *= 2;
            for (uint32_t r = from; r != to;) {
                auto next = from < to ? r + 1 : r - 1;
                auto key = std::min(r, next);
                const auto &s = boundary.segments[key];
                auto slot = std::find(s.edges, s.edges + s.count, e) - s.edges;
                starts[key][slot] = uint32_t(tokens.size());
                point[axis] = 2 * coords[r];
                tokens.push_back(point);
                if (normalize && s.count == 4) {
                    point[axis] = coords[r] + coords[next];
                    tokens.push_back(point);
                }
                r = next;
            }
            if (tokens.size() > UINT32_MAX) throw std::invalid_argument("Too many boundary tokens");
            offsets[e + 1] = uint32_t(tokens.size());
        }
        Vertices ids(tokens.size());
        std::vector<std::array<uint32_t, 4>> contacts;
        for (size_t r = 0; r < boundary.segments.size(); ++r) {
            const auto &s = boundary.segments[r];
            if (!s.count) continue;
            if (s.count != 2 && s.count != 4)
                throw std::invalid_argument("Unpaired boundary segment");
            bool split = normalize && s.count == 4;
            auto span = [&](int i) {
                uint32_t e = s.edges[i], start = starts[r][i], end = start + 1 + split;
                if (end == offsets[(e / 4 + 1) * 4]) end = offsets[e / 4 * 4];
                if (edges[e].start > edges[e].stop) std::swap(start, end);
                return std::pair(start, end);
            };
            auto pair = [&](int i, int j) {
                auto [a, b] = span(i);
                auto [c, d] = span(j);
                ids.join(a, c);
                ids.join(b, d);
                if (split) ids.join(starts[r][i] + 1, starts[r][j] + 1);
            };
            if (s.count == 2) {
                pair(0, 1);
                continue;
            }
            auto [a, b] = span(0);
            Point low = tokens[a];
            for (int &x : low)
                x /= 2;
            auto match = [&](int i, int j) {
                return same_voxel(component, low, patches[s.edges[i] / 4], patches[s.edges[j] / 4]);
            };
            int matches = 0;
            for (int i = 1; i <= 3; ++i) {
                int j = i % 3 + 1, k = j % 3 + 1;
                if (!match(0, i) || !match(j, k)) continue;
                ++matches;
                pair(0, i);
                pair(j, k);
                if (split)
                    ++normalized;
                else {
                    auto [c, d] = span(j);
                    contacts.push_back({a, b, c, d});
                }
            }
            if (matches != 1) throw std::invalid_argument("Ambiguous diagonal edge contact");
        }
        for (auto [a, b, c, d] : contacts)
            if (ids.find(a) == ids.find(c) && ids.find(b) == ids.find(d)) return false;

        // Parents always precede their children, so the same buffer can hold
        // final indices once all equivalences have been resolved.
        auto &index = ids.parent;
        for (uint32_t i = 0; i < tokens.size(); ++i) {
            if (index[i] == i) {
                index[i] = uint32_t(vertices.size());
                vertices.push_back(tokens[i]);
            } else
                index[i] = index[index[i]];
        }
        faces.reserve(tokens.size() - 2 * patches.size());
        for (size_t p = 0; p < patches.size(); ++p) {
            auto ring = offsets.data() + 4 * p;
            auto first = ring[0], end = ring[4];
            if (end - first == 4) {
                faces.push_back({index[first], index[first + 2], index[first + 1]});
                faces.push_back({index[first], index[first + 3], index[first + 2]});
                continue;
            }
            // Fill each half of the rectangle from its two subdivided legs.
            auto half = [&](uint32_t left, uint32_t apex, uint32_t right) {
                auto at = [&](uint32_t i) { return index[i == end ? first : i]; };
                for (auto i = apex; i > left; --i)
                    faces.push_back({at(i), at(i - 1), at(apex + 1)});
                for (auto i = apex + 1; i < right; ++i)
                    faces.push_back({at(left), at(i + 1), at(i)});
            };
            half(first, ring[1], ring[2]);
            half(ring[2], ring[3], end);
        }
        return true;
    }
};

nb::tuple mesh_components(Input<bool, 3> mask, Input<int64_t, 2> origins, int64_t height,
                          bool normalize) {
    const size_t copies = origins.shape(0);
    if (!mask.size() || !copies || origins.shape(1) != 3 || height < 0 || height > INT64_MAX / 2)
        throw std::invalid_argument("Expected a non-empty component, XYZ origins and image height");
    std::vector<std::array<float, 3>> vertices;
    std::vector<Face> faces;
    std::vector<Range> ranges;
    std::vector<Exact> unsafe;
    std::vector<int64_t> stats;
    {
        nb::gil_scoped_release release;
        Component component{
            mask.data(),
            {dimension(mask.shape(2)), dimension(mask.shape(1)), dimension(mask.shape(0))}};
        int64_t exposed = 0;
        auto patches = component.patches(exposed);
        Topology mesh;
        {
            Boundary boundary(patches);
            if (!mesh.build(component, patches, boundary, normalize))
                mesh.build(component, patches, boundary, true);
        }
        stats = {exposed, static_cast<int64_t>(patches.size()), mesh.normalized};
        if (mesh.vertices.empty() || copies > UINT32_MAX / mesh.vertices.size())
            throw std::invalid_argument("Mesh exceeds uint32 lattice indices");
        vertices.reserve(copies * mesh.vertices.size());
        faces.reserve(copies * mesh.faces.size());
        ranges.reserve(copies);
        for (size_t i = 0; i < copies; ++i) {
            const auto *origin = origins.data() + 3 * i;
            for (int a = 0; a < 3; ++a)
                if (origin[a] < 0 || origin[a] > INT64_MAX / 2 - component.size[a])
                    throw std::invalid_argument("Invalid component origin");
            if (origin[1] + component.size[1] > height)
                throw std::invalid_argument("Component exceeds image height");
            auto offset = uint32_t(vertices.size());
            int64_t face_start = faces.size();
            for (auto p : mesh.vertices) {
                Exact xyz = {2 * origin[0] + p[0], 2 * (height - origin[1]) - p[1],
                             2 * origin[2] + p[2]};
                if (std::max({xyz[0], xyz[1], xyz[2]}) >= (1 << 24)) unsafe.push_back(xyz);
                vertices.push_back(
                    {float(xyz[0]) * 0.5f, float(xyz[1]) * 0.5f, float(xyz[2]) * 0.5f});
            }
            for (auto f : mesh.faces)
                faces.push_back({f[0] + offset, f[1] + offset, f[2] + offset});
            ranges.push_back({offset, int64_t(vertices.size()), face_start, int64_t(faces.size())});
        }
    }
    return nb::make_tuple(output<float>(std::move(vertices), {vertices.size(), 3}),
                          output<uint32_t>(std::move(faces), {faces.size(), 3}),
                          output<int64_t>(std::move(ranges), {copies, 4}),
                          output<int64_t>(std::move(stats), {3}),
                          output<int64_t>(std::move(unsafe), {unsafe.size(), 3}));
}
} // namespace

NB_MODULE(_kernels, m) {
    m.def("merge_boolean_rectangles", &merge_boolean_rectangles, "mask"_a.noconvert());
    m.def("mesh_components", &mesh_components, "mask"_a.noconvert(), "origins"_a.noconvert(),
          "height"_a, "normalize"_a);
    bind_material(m);
}
