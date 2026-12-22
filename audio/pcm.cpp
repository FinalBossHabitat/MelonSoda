// Discord PCM frames contain 960 stereo pairs. Sum before applying a single
// gain to both channels, preserving the Python mixer's truncation toward zero.
#include <Python.h>
#include <algorithm>
#include <cstdint>
#include <cstdlib>
#include <cstring>

namespace {
constexpr size_t samples = 960 * 2;
using Frame = std::int16_t[samples];

PyObject* mix_frames(PyObject*, PyObject* frames) {
    std::int64_t mixed[samples] = {};
    for (Py_ssize_t i = 0; i < PyTuple_GET_SIZE(frames); ++i) {
        PyObject* frame = PyTuple_GET_ITEM(frames, i);
        if (!PyBytes_Check(frame)) {
            PyErr_SetString(PyExc_TypeError, "PCM frames must be bytes");
            return nullptr;
        }
        Frame input = {};
        const auto size = static_cast<size_t>(PyBytes_GET_SIZE(frame));
        std::memcpy(input, PyBytes_AS_STRING(frame), std::min(size, sizeof(input)));
        for (size_t j = 0; j < samples; ++j)
            mixed[j] += input[j];
    }

    std::int64_t peak = 0;
    for (auto value : mixed)
        peak = std::max(peak, std::abs(value));
    const double gain = peak > 30000 ? 30000.0 / peak : 1.0;
    Frame output;
    for (size_t j = 0; j < samples; ++j)
        output[j] = static_cast<std::int16_t>(mixed[j] * gain);
    return PyBytes_FromStringAndSize(reinterpret_cast<const char*>(output), sizeof(output));
}

PyMethodDef methods[] = {
    {"mix_frames", mix_frames, METH_VARARGS, "Combine signed 16-bit PCM frames."},
    {nullptr, nullptr, 0, nullptr}
};
PyModuleDef module = {PyModuleDef_HEAD_INIT, "_pcm", nullptr, -1, methods,
                      nullptr, nullptr, nullptr, nullptr};
}

PyMODINIT_FUNC PyInit__pcm() {
    return PyModule_Create(&module);
}
