"""Build the two DirectML graphs from the exact installed Argos en-zh 1.9 model.

This is a build-time conversion. The runtime only needs ONNX Runtime. The
binary layout follows CTranslate2 ModelSpec._serialize (binary 6, revision 7).
"""
from __future__ import annotations

from pathlib import Path
import struct

import numpy as np
import onnx
from onnx import TensorProto, helper, numpy_helper


ROOT = Path(__file__).resolve().parents[1]
MAX_LEN = 64


def read_weights(path):
    with path.open("rb") as f:
        def number(kind):
            return struct.unpack("<" + kind, f.read(struct.calcsize("<" + kind)))[0]

        def string():
            return f.read(number("H"))[:-1].decode("utf-8")

        if (number("I"), string(), number("I")) != (6, "TransformerSpec", 7):
            raise ValueError("Expected the bundled Argos en-zh 1.9 Transformer")
        weights = {}
        for _ in range(number("I")):
            key = string()
            shape = tuple(number("I") for _ in range(number("B")))
            dtype = {0: "<f4", 1: "i1", 2: "<i2", 3: "<i4"}[number("B")]
            weights[key] = np.frombuffer(f.read(number("I")), dtype=dtype).reshape(shape)
        for _ in range(number("I")):
            alias, source = string(), string()
            weights[alias] = weights[source]
    for part in ("encoder", "decoder"):
        if (weights[part + "/activation"] != 2 or weights[part + "/pre_norm"]
                or weights[part + "/num_heads"] != 8 or not weights[part + "/scale_embeddings"]):
            raise ValueError("Unexpected Transformer architecture")
    if not weights["decoder/start_from_zero_embedding"]:
        raise ValueError("Unexpected decoder initialization")
    return weights


class Graph:
    def __init__(self, weights):
        self.weights = weights
        self.nodes = []
        self.constants = []

    def const(self, value, dtype=None):
        name = "c" + str(len(self.constants))
        self.constants.append(numpy_helper.from_array(np.asarray(value, dtype=dtype), name))
        return name

    def op(self, op, *args, count=1, **attrs):
        outputs = [f"v{len(self.nodes)}_{i}" for i in range(count)]
        self.nodes.append(helper.make_node(op, list(args), outputs, **attrs))
        return outputs if count > 1 else outputs[0]

    def weight(self, prefix):
        # Store int8 constants and the per-output scales. ORT folds the casts
        # and dequantization during session preparation, once per model.
        matrix = self.op("Cast", self.const(self.weights[prefix + "/weight"]), to=TensorProto.FLOAT)
        return self.op("Div", matrix, self.const(self.weights[prefix + "/weight_scale"][:, None]))

    def linear(self, x, prefix, shared=None):
        w = shared or self.weight(prefix)
        return self.op("Gemm", x, w, self.const(self.weights[prefix + "/bias"]), transB=1)

    def residual_norm(self, x, delta, prefix):
        return self.op("LayerNormalization", self.op("Add", x, delta),
                       self.const(self.weights[prefix + "/layer_norm/gamma"]),
                       self.const(self.weights[prefix + "/layer_norm/beta"]), epsilon=1.e-6)

    def attention(self, x, prefix, mask, memory=None):
        projected = self.linear(x, prefix + "/linear_0")
        if memory is None:
            q, k, v = self.op("Split", projected, axis=1, count=3)
        else:
            q = projected
            k, v = self.op("Split", self.linear(memory, prefix + "/linear_1"), axis=1, count=2)
        shape = self.const([MAX_LEN, 8, 64], np.int64)

        def heads(z, transpose=False):
            return self.op("Transpose", self.op("Reshape", z, shape),
                           perm=[1, 2, 0] if transpose else [1, 0, 2])

        scores = self.op("MatMul", heads(q), heads(k, True))
        scaled = self.op("Mul", scores, self.const(0.125, np.float32))
        probs = self.op("Softmax", self.op("Add", scaled, mask), axis=-1)
        values = self.op("Transpose", self.op("MatMul", probs, heads(v)), perm=[1, 0, 2])
        merged = self.op("Reshape", values, self.const([MAX_LEN, 512], np.int64))
        out = self.linear(merged, prefix + ("/linear_1" if memory is None else "/linear_2"))
        return self.residual_norm(x, out, prefix)

    def ffn(self, x, prefix):
        hidden = self.linear(x, prefix + "/linear_0")
        swish = self.op("Mul", hidden, self.op("Sigmoid", hidden))
        return self.residual_norm(x, self.linear(swish, prefix + "/linear_1"), prefix)

    def build(self, part):
        decode = part == "decoder"
        f32, i32 = TensorProto.FLOAT, TensorProto.INT32
        info = helper.make_tensor_value_info
        inputs = [info("ids", i32, [MAX_LEN]), info("source_mask", f32, [1, 1, MAX_LEN])]
        embedding = self.weight("decoder/embeddings")
        values = self.op("Gather", embedding, "ids", axis=0)
        scale = np.full((MAX_LEN, 1), np.sqrt(512), np.float32)
        mask = "source_mask"
        if decode:
            inputs += [info("memory", f32, [MAX_LEN, 512]), info("step", i32, [1])]
            scale[0, 0] = 0
            mask = self.const(np.triu(np.full((1, MAX_LEN, MAX_LEN), -10000, np.float32), 1))
        position = self.const(self.weights[part + "/position_encodings/encodings"][:MAX_LEN])
        x = self.op("Add", self.op("Mul", values, self.const(scale)), position)
        for i in range(6):
            layer = f"{part}/layer_{i}"
            x = self.attention(x, layer + "/self_attention", mask)
            if decode:
                x = self.attention(x, layer + "/attention", "source_mask", "memory")
            x = self.ffn(x, layer + "/ffn")
        if decode:
            last = self.op("Gather", x, "step", axis=0)
            x = self.linear(last, "decoder/projection", shared=embedding)
        output = info(x, f32, [1, 65000] if decode else [MAX_LEN, 512])
        graph = helper.make_graph(self.nodes, part, inputs, [output], initializer=self.constants)
        model = helper.make_model(graph, opset_imports=[helper.make_opsetid("", 17)], ir_version=9)
        onnx.checker.check_model(model)
        return model


def main():
    weights = read_weights(ROOT / "models/translate-en_zh/model/model.bin")
    output = ROOT / "models/directml"
    output.mkdir(parents=True, exist_ok=True)
    for part in ("encoder", "decoder"):
        model = Graph(weights).build(part)
        path = output / (part + ".onnx")
        onnx.save(model, path)
        print(part, path.stat().st_size)


if __name__ == "__main__":
    main()
