#pragma once

#include <array>
#include <cstdint>
#include <memory>
#include <nanobind/nanobind.h>
#include <nanobind/ndarray.h>
#include <stdexcept>
#include <vector>

namespace nb = nanobind;
using namespace nb::literals;

template <typename T, int N>
using Input = nb::ndarray<nb::numpy, const T, nb::ndim<N>, nb::c_contig, nb::device::cpu>;

// The capsule keeps the moved allocation alive for every NumPy view.
template <typename T, typename Row>
auto output(std::vector<Row> &&rows, std::initializer_list<size_t> shape) {
    auto storage = std::make_unique<std::vector<Row>>(std::move(rows));
    auto *data = storage->data();
    nb::capsule owner(storage.get(),
                      [](void *ptr) noexcept { delete static_cast<std::vector<Row> *>(ptr); });
    storage.release();
    return nb::ndarray<nb::numpy, T>(data, shape, owner);
}

void bind_material(nb::module_ &m);
