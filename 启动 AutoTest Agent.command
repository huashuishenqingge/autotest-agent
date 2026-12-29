#!/bin/zsh -f
# Finder starts Terminal outside the project. Resolve the actual file even via a symlink.
cd -P -- "${0:A:h}" || exit 1
print 'AutoTest Agent  ·  历史回放'
print '浏览已保存的实验结果，无需 Docker 或模型密钥。保持本窗口打开，按 Control+C 结束。'
for interpreter in "$PWD/.venv/bin/python3" /opt/homebrew/bin/python3.12 /usr/local/bin/python3.12 python3.12 python3.11 python3; do
    if "$interpreter" -c 'import sys; sys.exit(sys.version_info < (3, 11))' 2>/dev/null; then
        exec "$interpreter" -B -m web.server --evidence --open-browser --port 8770
    fi
done
print '未找到 Python 3.11 或更高版本。安装 Python 3.12 后可再次双击此文件。'
print '正在打开随附的离线演示。'
exec /usr/bin/open "$PWD/交付文档/大作业完整汇报/离线演示.html"
