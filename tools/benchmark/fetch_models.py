"""Download the ONNX models, pinned to fixed revisions, to D:."""
from huggingface_hub import hf_hub_download

ROOT = "D:/MediaManagerData/models"
S2 = ("onnx-community/siglip2-base-patch16-224-ONNX", "dedd1e35000301332db9d8d769b3c0f9d5af72ad")
FILES = [
    ("immich-app/buffalo_s", "0ff1751885575e62e084dff70549ce24a11fa5dc", "buffalo_s",
     ["detection/model.onnx", "recognition/model.onnx"]),
    ("immich-app/buffalo_l", "d09715916a0778919a770c343533641e250b8699", "buffalo_l",
     ["detection/model.onnx", "recognition/model.onnx"]),
    (*S2, "siglip2", ["onnx/vision_model.onnx", "onnx/vision_model_int8.onnx",
                      "onnx/text_model_int8.onnx", "tokenizer.json", "preprocessor_config.json"]),
]
for repo, revision, folder, names in FILES:
    for name in names:
        hf_hub_download(repo, name, revision=revision, local_dir=f"{ROOT}/{folder}")
    print(folder, "ready")
