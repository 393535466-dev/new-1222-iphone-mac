#!/bin/bash
# Optional on-device OpenSkydive runtime. Run only from the Mac user's account.
set -euo pipefail
umask 077
here="$(cd "$(dirname "$0")" && pwd -P)"
home="$HOME/.palm-skydive"
sky="$home/upstream"
revision=abb3c50525afcb234c7387a5ac45c18e8ad8f332
test "$(uname -s)-$(uname -m)" = Darwin-arm64 || { echo "需要 Apple Silicon Mac"; exit 1; }
mkdir -p "$home"
if [[ ! -e "$sky" ]]; then
    git clone --no-checkout https://github.com/Steelman-Labs/open-skydive.git "$sky"
    git -C "$sky" checkout --detach "$revision"
    git -C "$sky" submodule update --init --recursive
fi
[[ "$(git -C "$sky" rev-parse HEAD)" = "$revision" ]] || {
    echo "已有其他版本的 OpenSkydive，已保留。请使用文档指定的版本。"; exit 1;
}
if [[ ! -x "$sky/.venv/bin/python" ]]; then
    (cd "$sky" && uv sync --frozen --python 3.13 --no-dev)
fi
if [[ ! -x "$home/vision/bin/mlx_vlm.server" ]]; then
    if [[ ! -e "$home/vision" ]]; then uv venv --python 3.13 "$home/vision"; fi
    uv pip install --python "$home/vision/bin/python" 'mlx-vlm==0.8.5'
fi
if [[ ! -f "$home/qwen/config.json" ]] || ! compgen -G "$home/qwen/*.safetensors" >/dev/null; then
    "$home/vision/bin/hf" download mlx-community/Qwen3-VL-4B-Instruct-4bit --local-dir "$home/qwen"
fi
cd "$sky"
"$sky/.venv/bin/python" - <<'PY'
from pathlib import Path
from secrets import token_urlsafe
from open_skydive.settings import Settings
env = Path(".env")
model = Path.home() / ".palm-skydive/qwen"
if not env.exists():
    with env.open("x") as handle:
        handle.write("OPENAI_BASE_URL=http://127.0.0.1:18942/v1\n")
        handle.write(f"OPENAI_API_KEY={token_urlsafe(32)}\nOPENAI_MODEL={model}\n")
        handle.write('OPENAI_MODEL_PARAMS={"temperature":0.1,"max_output_tokens":1200}\n')
        handle.write("COMPACT_TOKENS=10000\nDEXTER_SERVER_URL=\nSESSIONS_DIR=tmp/sessions\n")
cfg = Settings.load()
if cfg.openai_base_url.rstrip("/") != "http://127.0.0.1:18942/v1" or cfg.openai_model != str(model) or cfg.dexter_server_url:
    raise SystemExit("现有 OpenSkydive 配置不符合本机模式，已保留原文件。请查看 README。")
PY
"$sky/.venv/bin/python" "$here/sky_bundle.py"
echo "准备完成。在掌控菜单栏选择「启动电脑任务 · OpenSkydive」。"
