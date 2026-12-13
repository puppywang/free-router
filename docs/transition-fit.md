# 让差分对重新选择换层位置

55 × 55 mm 六层 VL822 从空板自动布通 104 网。推荐 [12 mil 自动布局版](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-auto12.html#DP17)。SSRX0 正、负两线现在都经过顶层、底层、顶层，顶层各 21.3163 mm，底层各 10.4476 mm。两次孔壁合计 3.0068 mm，每根端到端仍为 34.7707 mm。分层长度差从 0.7150 mm 降至约 0.00000005 mm，接近数值计算精度。

[换层点 1](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-auto12.html#via-DP17-1) · [换层点 2](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-auto12.html#via-DP17-2) · [走线和孔位](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/auto12/tracks.json) · [独立复核记录](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/checked-auto12.json) · [路由报告](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/auto12/report.json)

## 怎样判断是否改善

分层差取各信号层 P、N 平面铜长差绝对值之和的一半。累计差是从同一端沿实际路径走到对应换层点时两根线的长度差，包含此前走过的孔壁。工具从两端分别计算，并限制最坏累计差。主方案从主控端方向量到第一处换层，累计差从 0.3632 增至 0.7774 mm，第二处从 1.0782 降至 0.7774 mm。最坏值下降 27.9%。几何长度匹配仍会留下局部偏差。

| 同一输入的前后对照 | SSRX0 分层差，mm | 最坏换层点累计差，mm | 全板最远回流，mil | 线段 / 过孔 | 异网线孔圆形 / 八边形，mil |
| --- | ---: | ---: | ---: | ---: | ---: |
| [允许移件，12 mil](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/metrics-auto12.json) | 0.7150 → <0.000001 | 1.0782 → 0.7774 | 66.5 → 60.2 | 1303 / 191 | 12.168 / 12.101 |
| [禁止移件，12 mil](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/metrics-fixed12.json) | 0.7150 → <0.000001 | 1.0782 → 0.8282 | 63.9 → 63.9 | 1311 / 191 | 12.168 / 11.510 |
| [三组电容错位，9.35 mil](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/metrics-joint935.json) | 0.7759 → 0.2342 | 1.0566 → 1.0566 | 55.9 → 55.9 | 1342 / 193 | 9.400 / 8.591 |

- 三组均从未布线输入开始，三种 Freerouting 冻结导入检查均为零未连、零违规。线孔指标针对差分线至异网非地过孔的边缘距离。[固定布局版](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-fixed12.html#DP17)和[多组错位版](file:///E:/HomeProject/free-router/runs/transition-fit-20261213/review-joint935.html#DP17)仍有保守八边形间距低于目标的地方。
- 主方案自动将 CTX9、CTX10 各左移 24 mil。新步骤改写 7 段线并增加 2 段，移动 2 个信号孔和 2 个地孔。全板线长和孔数保持不变。SSRX0 12 组近目标节距平行线段的节距及投影重叠总长均保持不变。相邻的 TX0 电容前段也获益。22 处回流检查有 5 处缩短、17 处不变。
- 19 对点对点换层顺序对称，计入孔壁后最大总长差为 0.001018 mm。5 条串联电容通道最差也为 0.001018 mm。USB-C 镜像分支 DP20 另计，最差 0.773128 mm，低于该分支 1.27 mm 限值。19 对分层差合计由 1.9520 降到 1.2371 mm，HSD3 和 DP19 仍有约 0.7682、0.4356 mm。
- 布线、平面连通和间距数据来自离线模型。在线工程未改变。嘉立创 EDA 原生重铺铜、DRC、阻抗和时域信号完整性均待复核。

## 框架实现

1. [候选生成](file:///E:/HomeProject/free-router/free_router/transition_arms.py)从铜线图识别哪根线在哪一层偏长，沿任一极性试探转移直线段、两处拆分、对侧增加斜角和收浅既有蛇形补偿。首选完整转移，也允许部分转移。通过旋转方向向量和实际线宽计算可用空间，保留端点、线宽、过孔数和层序。没有为 VL822 指定位号、坐标或过孔序号。
2. [候选筛选](file:///E:/HomeProject/free-router/free_router/transition_fit.py)对每个候选检查真实导体路径、分层差、双端换层累计差、成对孔距和中段耦合。主方案比较了 38 种几何候选。每根线的端到端长度变化须小于等于 0.0000001 mm。
3. [回流重分配](file:///E:/HomeProject/free-router/free_router/transition_ground.py)只释放能追溯到本轮新增操作的独立地孔。枚举附近允许的位置，记录一个孔能覆盖的全部换层点，联合选择一个或两个位置。每处回流的精确距离都不得增加，随后检查原始地平面开窗、完整焊环、地平面连通与钻孔。主方案采样 3584 个位置。多组错位版用完 32768 个采样预算后，找到无需移动地孔的一端补偿方案。
4. [反向复核](file:///E:/HomeProject/free-router/bench/audit_transition_fit.py)依据最终铜线确认新增线段、成对层序、孔位归属、铜长和回流。移除新增段并还原修改后核对上一阶段 SHA-256，再继续复核原有的分层调整及普通网、回流孔置换。原始导出记录保留整数和小数的序列化差异。冻结检查失败时自动尝试上一版。
5. 仅在空板重建时启动，处理已有对称换层且只使用两个信号层的点对点线路。当前要求同一地网参考，分层差至少 0.05 mm。每板最多检查 192 个几何候选、32768 个地孔位置、8 个完整验证候选，最多接受 4 对。布线预算小于 512 时跳过。小预算、其他参考网络和不同走线形状都可能保留原解。

## 本机复跑

为复现本阶段，命令已关闭后续的[换层点累计差优化](file:///E:/HomeProject/free-router/docs/prefix-fit.md)。在仓库根目录的 PowerShell 里执行。依赖本机归档的空板、层高、通道清单及冻结检查工具。对照组使用前一阶段的相同输入和位移约束。单独关闭这一步用 `--no-transition-fit`。如还要跳过前一阶段的线性优化，同时传入 `--no-layer-fit`。

```powershell
$root = "runs/transition-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/stitch-fit-20261213'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$name = 'auto12'
$out = "$root/$name"
$review = "$root/checked-$name.json"
$old = "$archive/$name"
$prior = "$archive/checked-$name.json"
python -Bu -m free_router route-pairs --no-prefix-fit --work $fixture --reference-gap 12 --budget 120000 --placement-limit 2 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.compare_signal_trials --label fitted --trial $old $prior --label transferred --trial $out $review --out "$root/metrics-$name.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
python -B -m bench.trial_view --routed $out --review $review --compare $old $prior --out "$root/review-$name.html"
```

固定布局将名称换为 `fixed12`，令 `--placement-limit 0`。多组扰动输入用 `joint935`、`input-joint`、`--reference-gap 9.35` 和 `--placement-limit 2`。归档指标还包含早于线性优化的 `original` 一列。

[专项测试](file:///E:/HomeProject/free-router/tests/test_transition_fit.py)包含无外部工程依赖的四层单换层例子、交换极性、反向线段、保护网络、障碍和预算限制、记录篡改，以及六层双端换层与地孔归属复核。

```powershell
python -B -m unittest discover -s tests -p test_transition_fit.py -v
python -B -m unittest discover -s tests -q
```
