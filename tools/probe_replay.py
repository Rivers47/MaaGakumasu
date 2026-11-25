"""离线回放：把 debug/card_probe/ 里的截图重新喂给 CardProbe，不需要开游戏。

用途：改了识别代码后，先在这里跑一遍历史上真实帧，确认没退化（张数、卡名、可打性）。
用法：python tools/probe_replay.py [帧目录]
"""
import importlib.util, sys, types, json
from dataclasses import dataclass
import pathlib
from pathlib import Path
import numpy as np
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]

# ---- 桩：maa / utils ----
class _Logger:
    def __init__(self): self.lines=[]
    def _log(self, msg, *a, **k): self.lines.append(str(msg))
    info=warning=error=debug=_log
    def exception(self, msg, *a, **k): self.lines.append("EXC: " + str(msg))
logger = _Logger()

class CustomAction:
    @dataclass
    class RunArg:
        node_name: str = ""
        custom_action_param: str = ""
class AgentServer:
    @staticmethod
    def custom_action(name):
        def deco(cls): cls._registered = name; return cls
        return deco
class Context: ...

sys.modules['maa'] = types.ModuleType('maa')
sys.modules['maa.context'] = types.SimpleNamespace(Context=Context)
sys.modules['maa.custom_action'] = types.SimpleNamespace(CustomAction=CustomAction)
sys.modules['maa.agent'] = types.ModuleType('maa.agent')
sys.modules['maa.agent.agent_server'] = types.SimpleNamespace(AgentServer=AgentServer)
sys.modules['utils'] = types.SimpleNamespace(logger=logger)

# ---- 真实的 card_art，挂到 custom.vision.card_art ----
spec = importlib.util.spec_from_file_location('custom.vision.card_art', ROOT/'agent/custom/vision/card_art.py')
card_art = importlib.util.module_from_spec(spec)
sys.modules['custom'] = types.ModuleType('custom')
sys.modules['custom.vision'] = types.ModuleType('custom.vision')
sys.modules['custom.vision.card_art'] = card_art
spec.loader.exec_module(card_art)
card_art.DEFAULT_INDEX_DIR = ROOT/'config/card_art'

# ---- 导入 probe ----
spec = importlib.util.spec_from_file_location('probe', ROOT/'agent/custom/action/probe.py')
probe = importlib.util.module_from_spec(spec)
sys.modules['probe'] = probe
spec.loader.exec_module(probe)

import glob, os
frames = sorted(glob.glob(str(ROOT.parent/'MaaGakumasuDev/debug/card_probe/*.png')), key=os.path.getmtime)
assert frames, 'no capture frames'
frames = frames[-8:]

class Ctx:
    class tasker:
        class controller:
            class post_screencap:
                @staticmethod
                def wait(): return types.SimpleNamespace(get=lambda: image)

action = probe.CardProbeAuto()
argv = CustomAction.RunArg(
    custom_action_param=json.dumps({"once": True, "save_frame": False, "use_detector": False})
)
for frame in frames:
    logger.lines = []
    image = np.asarray(Image.open(frame).convert("RGB"))[:, :, ::-1]
    action.run(Ctx(), argv)
    print("=" * 20, pathlib.Path(frame).name)
    for line in logger.lines:
        print(line)
    if not any("认出" in line or "未识别到手牌" in line for line in logger.lines):
        raise SystemExit("probe produced no verdict: " + frame)
print("回放完成：", len(frames), "帧")
