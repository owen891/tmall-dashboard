"""pytest 会话级隔离：测试不继承部署私有的运行环境。

测试夹具（`gate_fixture`/各用例的 seed）用的是中性的默认品类标签与 `default`
店铺 ID，而部署机上往往通过 setx/env 带着真实经营值。这些值一旦漏进来，
`services/category_mode_service.py` 在**模块导入时**就把 `TMALL_CATEGORY_LABEL`
读成 `SOCK_LABEL`，品类过滤随即筛空，表现为一批与本次改动无关的失败
（2026-10-29 实测：带本机 env 时 36 个用例失败，清掉后全绿）。

`.github/workflows/quality-gate.yml` 走 `scripts/run_quality_gates.py`，那里
已经清过这批变量；本文件让**直接跑 `python -m pytest tests`** 也有一致语义，
避免「本地红、CI 绿」或反过来的假失败。

只做删除，不预设任何值：想让某个用例看到特定环境，用
`unittest.mock.patch.dict` / `monkeypatch.setenv` 显式声明。
"""
import os

# 与 scripts/run_quality_gates.py:55-61 的清单一一致：部署私有的服务、
# 品类、店铺、浏览器与端口选择。
_DEPLOYMENT_PRIVATE_KEYS = (
    'DATABASE_URL', 'TMALL_PORT', 'TMALL_SMOKE_BASE', 'BASE', 'TMALL_CDP_PORT',
    'TMALL_CHROME', 'TMALL_CHROME_PATH', 'PW_CHROMIUM', 'NODE_OPTIONS',
    'TMALL_SHOP_ID', 'TMALL_LEGACY_SHOP_ID', 'TMALL_CATEGORY_LABEL',
    'TMALL_CAPABILITY_ONLY', 'TMALL_SMOKE_PAGE',
    'TMALL_GATE_SERVER_MODE', 'TMALL_GATE_PORT', 'TMALL_GATE_READY',
    'TMALL_GATE_BROWSER_SCOPE', 'TMALL_GATE_PYTEST_PHASE',
)

# 门禁运行器（scripts/run_quality_gates.py）已经做过一次环境隔离，且
# integration 的 browser-pytest 阶段需要 TMALL_GATE_BROWSER_SCOPE /
# TMALL_SMOKE_BASE / TMALL_GATE_READY 才能连上 owned service——这里再清一遍
# 会把该阶段弄挂（2026-11-12 实测）。TMALL_GATE_NONCE + TMALL_GATE_ROOT 只由
# 门禁运行器设置且不在清理清单里，检测到即视为「已在门禁环境内」，跳过清理。
if not (os.environ.get('TMALL_GATE_NONCE') and os.environ.get('TMALL_GATE_ROOT')):
    for _key in _DEPLOYMENT_PRIVATE_KEYS:
        os.environ.pop(_key, None)
    del _key