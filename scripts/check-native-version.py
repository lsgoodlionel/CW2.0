#!/usr/bin/env python3
"""运行打包后的无副作用元数据入口，核验原生安装包实际嵌入版本。"""
import argparse
import json
import os
from pathlib import Path
import plistlib
import subprocess
import sys
import tempfile

ROOT=Path(__file__).resolve().parents[1]
parser=argparse.ArgumentParser(description=__doc__)
parser.add_argument('--commit',required=True)
args=parser.parse_args()
expected=json.loads((ROOT/'frontend/public/version.json').read_text())
expected['build_commit']=args.commit
assert json.loads((ROOT/'frontend/dist/build-info.json').read_text())==expected, '安装包内前端构建身份不一致'
binary=ROOT/'dist'/('CWFinance.exe' if sys.platform=='win32' else 'CWFinance.app/Contents/MacOS/CWFinance' if sys.platform=='darwin' else 'CWFinance')
with tempfile.TemporaryDirectory(prefix='cw-native-version-') as tmp:
    output=Path(tmp)/'build-info.json'
    subprocess.run([str(binary),'--build-info-json',str(output)],check=True,timeout=90)
    actual=json.loads(output.read_text())
    if actual!=expected:raise SystemExit(f'原生包构建信息不一致：{actual}')
if sys.platform=='darwin':
    info=plistlib.loads((binary.parents[1]/'Info.plist').read_bytes())
    assert info['CFBundleShortVersionString']==expected['version']
    assert info['CFBundleVersion']==expected['version']
if sys.platform=='win32':
    result=subprocess.check_output(['powershell','-NoProfile','-Command','(Get-Item -LiteralPath $env:CW_NATIVE_TEST_EXE).VersionInfo.ProductVersion'],
        env={**os.environ,'CW_NATIVE_TEST_EXE':str(binary)},text=True).strip()
    assert result==expected['version']+'.0',result
print('原生安装包版本、构建提交、日期及平台资源核验通过：'+expected['version'])
