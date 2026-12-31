"""A stand-in for the small language model: it compares words, needs no download and always gives the same numbers."""

import hashlib

import numpy as np

from second_memory.text import content_tokens


class Words:
    def embed(self, texts):
        out = []
        for text in texts:
            v = np.zeros(512, dtype=np.float32)
            v[0] = 0.01
            for word in content_tokens(text):
                v[1 + int(hashlib.sha256(word.encode()).hexdigest(), 16) % 511] += 1
            out.append((v / np.linalg.norm(v)).tobytes())
        return out
