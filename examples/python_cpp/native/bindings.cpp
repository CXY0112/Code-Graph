#include <pybind11/pybind11.h>
#include "arithmetic.hpp"

int increment(int value) {
    return add_one(value);
}

auto increment_callback() {
    return &increment;
}

PYBIND11_MODULE(native_math, module) {
    module.def("increment", &increment);
}
