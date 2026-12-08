"""让测试可以直接导入与 HA 无关的纯逻辑模块（不触发集成包的 __init__）。"""

import sys
from pathlib import Path

COMPONENT_DIR = Path(__file__).resolve().parent.parent / "custom_components" / "peacefair_energy"
sys.path.insert(0, str(COMPONENT_DIR))
