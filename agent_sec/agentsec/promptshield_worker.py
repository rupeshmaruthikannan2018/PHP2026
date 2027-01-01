"""Runs inside PromptShield's own Python: python promptshield_worker.py <project folder>

Standalone on purpose. It imports nothing from agentsec, so PromptShield can keep
its own environment (PyTorch and friends) apart from the agent's.
"""

import json
import sys


def main() -> None:
    out, sys.stdout = sys.stdout, sys.stderr  # libraries print; answers must stay clean
    sys.path.insert(0, sys.argv[1])
    pipeline = None
    for line in sys.stdin:
        try:
            if pipeline is None:
                from promptshield import classifier
                from promptshield.pipeline import Pipeline

                # Layers 1 and 2. The LLM judge needs Ollama and takes seconds a sentence.
                pipeline = Pipeline(use_judge=False)
                if not classifier.available():
                    raise RuntimeError("its trained model is missing (models/classifier_ft.joblib)")
            texts = json.loads(line)["texts"]
            verdicts = pipeline.scan_many(texts, source="context")
            answer = {"results": [[v.blocked, v.category or ""] for v in verdicts]}
        except ImportError as e:
            pipeline, answer = None, {"error": f"its Python lacks a package: {e.name}"}
        except Exception as e:
            pipeline, answer = None, {"error": f"{type(e).__name__}: {e}"[:200]}
        out.write(json.dumps(answer) + "\n")
        out.flush()


main()
