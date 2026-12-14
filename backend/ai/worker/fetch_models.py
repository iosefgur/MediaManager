"""Download the two Phase 4 models, pinned to fixed revisions, into the model directory.

    python -m backend.ai.worker.fetch_models            (needs `pip install huggingface_hub`)

The target is MM_MODEL_DIR (default D:\\MediaManagerData\\private\\data\\models), never the repository.
About 1.6 GB in all. The revisions are the ones of the architecture document ("AI worker").
"""

from __future__ import annotations

import os
import sys

from backend.ai.worker.config import DEFAULT_MODEL_DIR

SIGLIP = ("onnx-community/siglip2-base-patch16-224-ONNX", "dedd1e35000301332db9d8d769b3c0f9d5af72ad")
BUFFALO_L = ("immich-app/buffalo_l", "d09715916a0778919a770c343533641e250b8699")
FILES = [
    (*BUFFALO_L, "buffalo_l", ["detection/model.onnx", "recognition/model.onnx"]),
    (*SIGLIP, "siglip2", ["onnx/vision_model.onnx", "onnx/text_model.onnx", "tokenizer.json"]),
]


def main() -> int:
    from huggingface_hub import hf_hub_download

    root = os.environ.get("MM_MODEL_DIR") or DEFAULT_MODEL_DIR
    for repo, revision, folder, names in FILES:
        for name in names:
            hf_hub_download(repo, name, revision=revision, local_dir=f"{root}/{folder}")
        print(folder, "ready")
    return 0


if __name__ == "__main__":
    sys.exit(main())
