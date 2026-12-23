"""录入企业微信通知用的AI-CRM 设备凭证（隐藏输入，不回显、不打印），然后发一条测试通知。

在终端里运行（任意目录都行）：
  "$HOME/Library/Application Support/AhamVoice/venvs/asr/bin/python" \
    "$HOME/Library/Application Support/AhamVoice/releases/20261123-wecom-notify/scripts/set_crm_notify.py"

凭证在 https://ai.example.com/me 的「新增设备凭证」里领，设备名可填「录音服务」。
写入 AhamVoice/private/crm-notify.json（0600）。录音服务每次读取，不用重启。
"""
import getpass
import json
import os
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
os.environ.setdefault('RECORDING_AI_HOME', str(Path.home() / 'Library/Application Support/AhamVoice'))
sys.path.insert(0, str(ROOT))

DEFAULT_URL = os.environ.get('CRM_NOTIFY_URL', 'https://example.com/api/notify/me')


def main():
    if not sys.stdin.isatty():
        print('请在终端里直接运行（不接受管道输入）。')
        return 2
    from backend.app import main as m, voice_integration as v
    token = getpass.getpass('粘贴 CRM 设备凭证（aicrm_ 开头，输入不显示），回车确认：').strip()
    if not token.startswith('aicrm_') or len(token) < 20:
        print('格式不对：需要 /me 页新领的 aicrm_ 开头的设备凭证。未写入。')
        return 1
    target = m.BASE / 'private' / 'crm-notify.json'
    target.parent.mkdir(parents=True, exist_ok=True)
    fd = os.open(target, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, 'w') as f:
        json.dump({'url': DEFAULT_URL, 'token': token}, f)
    os.chmod(target, 0o600)
    print('已保存，正在发测试通知…')
    status, detail = v.send_notification('企业微信通知已接通：以后每条新录音处理完，会在这里收到标题、客户和概览。',
                                         f'setup-test-{int(time.time())}')
    if status in ('ok', 'duplicate'):
        print('测试通知已被企业微信接收，到企业微信里看看有没有收到。')
        return 0
    print(f'测试通知没发出去：{detail}')
    print('凭证已保存；CRM 那边上线 /api/notify/me 之前会一直失败，上线后重跑本脚本再测。')
    return 1


if __name__ == '__main__':
    sys.exit(main())
