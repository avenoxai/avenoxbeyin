"""Set up the optional local E5 worker in a dedicated, user-owned directory."""
import argparse
import hashlib
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import urllib.request
import venv

MODEL = "https://huggingface.co/intfloat/multilingual-e5-base/resolve/d128750597153bb5987e10b1c3493a34e5a4502a/"
PACKAGES = (
    "numpy==2.3.5",
    "onnxruntime==1.32.0",
    "tokenizers==0.23.3",
    "pywin32==312",
)
FILES = {
    "model.onnx": ("onnx/model_qint8_avx512_vnni.onnx",
                   "2523551878658b305550d8759443822dbfda9ed9c8012ef2c354ba2c5b9de503"),
    "tokenizer.json": ("tokenizer.json",
                       "62c24cdc13d4c9952d63718d6c9fa4c287974249e16b7ade6d5a85e7bbb75626"),
}


def verify(path, digest):
    with path.open("rb") as stream:
        if hashlib.file_digest(stream, "sha256").hexdigest() != digest:
            raise ValueError("Unexpected E5 file: " + path.name)


def setup(home):
    if sys.platform != "win32" or home.resolve() != home or not home.is_dir():
        raise ValueError("Run prepare first on Windows")
    env, folder = home/"venv", home/"e5"
    if any(p.resolve() != p for p in [env, folder]):
        raise ValueError("Unexpected link")
    if not env.exists():
        venv.create(env, with_pip=True)
    exe = env/"Scripts/python.exe"
    if not (env/"pyvenv.cfg").is_file() or exe.resolve() != exe:
        raise ValueError("Expected dedicated venv")
    subprocess.run([str(exe), "-I", "-m", "pip", "install", "--only-binary=:all:",
                    *PACKAGES], check=True)
    folder.mkdir(exist_ok=True)
    for name, (source, digest) in FILES.items():
        target = folder/name
        if target.resolve() != target:
            raise ValueError("Unexpected model link")
        if not target.exists():
            with tempfile.TemporaryDirectory(dir=folder) as tmp:
                part = Path(tmp)/name
                with urllib.request.urlopen(MODEL+source, timeout=120) as data, part.open("xb") as stream:
                    shutil.copyfileobj(data, stream)
                verify(part, digest)
                part.rename(target)
        verify(target, digest)
    print("E5 dosyaları doğrulandı. kur.py check ile çıkarımı sınayın.")


if __name__ == "__main__":
    for stream in (sys.stdout, sys.stderr):
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(encoding="utf-8", errors="replace")
    parser = argparse.ArgumentParser()
    parser.add_argument("--apply", action="store_true")
    if parser.parse_args().apply:
        setup(Path.home()/".ruya")
    else:
        print("Windows • ~/.ruya/venv • PyPI:", ", ".join(PACKAGES))
        print("E5 + tokenizer • 296 MB •", MODEL)
