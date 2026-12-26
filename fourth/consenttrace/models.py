"""The two models that can be trained: logistic regression and a small neural network."""

import hashlib

import numpy as np


def feature_count(contract):
    """Columns after encoding: a bias, one per number, one per listed category."""
    return 1 + sum(len(f["values"]) if "values" in f else 1 for f in contract["features"])


def size(contract):
    columns, model = feature_count(contract), contract["model"]
    if model["kind"] == "logistic":
        return columns
    return (columns + 1) * model["hidden"] + 1


def initial(contract):
    """Starting weights. A network's come from a hash, so everyone starts from the same ones."""
    if contract["model"]["kind"] == "logistic":
        return [0.0] * size(contract)
    n, seed = size(contract), contract["model"]["seed"]
    return [0.5 * (int(hashlib.sha256(f"{seed}/{i}".encode()).hexdigest()[:13], 16) / 2**52) - 0.25
            for i in range(n)]


def _forward(model, w, x):
    w = np.asarray(w, dtype=np.float64)
    if model["kind"] == "logistic":
        return None, None, x @ w
    hidden, columns = model["hidden"], x.shape[1]
    first = w[:columns * hidden].reshape(columns, hidden)
    out = w[columns * hidden:]
    z = np.tanh(x @ first)
    return z, out, z @ out[:hidden] + out[hidden]


def sigmoid(v):
    return 1 / (1 + np.exp(-np.clip(v, -500, 500)))


def predict(model, w, x):
    return sigmoid(_forward(model, w, x)[2])


def gradients(model, w, x, y):
    """One gradient per person, as rows. Clipping needs them separate."""
    z, out, logit = _forward(model, w, x)
    error = sigmoid(logit) - y
    if model["kind"] == "logistic":
        return error[:, None] * x
    hidden = model["hidden"]
    back = error[:, None] * out[:hidden] * (1 - z * z)
    first = (x[:, :, None] * back[:, None, :]).reshape(len(x), x.shape[1] * hidden)
    return np.hstack([first, error[:, None] * z, error[:, None]])
