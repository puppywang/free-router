# 按冲突分组联合求解与整板自动择优

55 × 55 mm 六层 VL822 从同一空板开始。固定布局，异网线孔目标 12.25 mil，两版都接通 104 网。新版自动选出少 5 个过孔、少 4 次点对点信号换层、整板走线短 5.248 mm 的结果。最远回流由 72.2 降到 63.9 mil。最窄处等于试验目标 12.25 mil，无额外间距余量。

[比较 DP14 两种走法](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.25.html#DP14) · [查看 SSRX0 局部调整](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.25.html#local-2) · [查看最终最窄点](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.25.html#envelope) · [独立验收](file:///E:/HomeProject/free-router/runs/regions-20261213/checked-fixed12.25.json)

## 如何看对照图

- “严格重布 / 自动择优”展示相同板框、器件位置和目标下，两次完整布线的结果。切换时保留视角。展开“有局部指标增加”可跳到对应差分对。DP14 两根线由各两次换层改为全程顶层，长度从 29.346 / 29.320 mm 降到 26.485 / 26.485 mm。
- “局部调整前 / 调整后”展示选中方案的最后一次修复。调整前取自同一份 12 mil 构造的铜线，SHA-256 必须与修复日志匹配。图中多条相邻线段靠近同一孔时可共用一个查看位置。9 处线段与过孔的冲突共涉及 5 个位置，按网络关系分成 4 组，最终移动 4 个孔、改动 49 段线。电源孔、镜像分支和器件位置不动。
- 两次完整布线间，整板最差指标改善或保持时，个别差分对可以有取舍。12.25 mil 下，DP17 和 DP12 最远回流分别从 36.2 和 26.8 变为 59.9 和 54.1 mil。DP19 分层差从 0.62027 增到 0.65321 mm，换层点累计差从 0.64864 增到 0.65312 mm。DP8 较长一线增加 0.043 mm。以上为相同目标的整板方案比较。在各自候选内部做局部调整时，每处回流和两端累计差仍逐点限制不得增加。

## 固定布局的实测结果

所有目标均为本次算法试验采用的八边形铜边间距，只检查差分线与异网非地过孔，排除同一差分对内部。普通线宽、编辑器间距、过孔尺寸、钻孔间距、参考面与高速信号约束继续生效。

| 目标 mil | 最小值 mil | 组数 / 冲突数 | 线段 / 移孔 | 整板孔数 | 最大回流 mil | 整板缩短 mm |
| ---: | ---: | ---: | ---: | ---: | ---: | ---: |
| [12.18](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.18.html#DP14) | [12.1945](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.18.html#envelope) | [2 / 5](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.18.html#repair) | 36 / 3 | 196 → 191 | 72.2 → 63.9 | [4.925](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.18.json) |
| [12.20](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.2.html#DP14) | [12.2150](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.2.html#envelope) | [3 / 7](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.2.html#repair) | 45 / 3 | 196 → 191 | 72.2 → 63.9 | [5.249](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.2.json) |
| [12.22](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.22.html#DP14) | [12.2500](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.22.html#envelope) | [4 / 9](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.22.html#repair) | 47 / 4 | 196 → 191 | 72.2 → 63.9 | [5.248](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.22.json) |
| [12.25](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.25.html#DP14) | [12.2500](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.25.html#envelope) | [4 / 9](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.25.html#repair) | 49 / 4 | 196 → 191 | 72.2 → 63.9 | [5.248](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.25.json) |
| [12.40](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.4.html#DP14) | [12.4020](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.4.html#envelope) | [4 / 13](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.4.html#repair) | 102 / 11 | 196 → 191 | 72.9 → 63.8 | [5.419](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.4.json) |
| [12.50](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.5.html#DP14) | [12.5020](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.5.html#envelope) | [4 / 13](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.5.html#repair) | 102 / 11 | 196 → 191 | 72.9 → 63.8 | [0.077](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-12.5.json) |

### 12.50 mil 下联动回流地孔

[严格版和自动择优版](file:///E:/HomeProject/free-router/runs/regions-20261213/choice-12.5.html#DP17)从同一固定布局起步，重复求解的严格铜线与记录的备用铜线哈希一致。自动择优使点对点差分线含孔壁总长缩短 7.047 mm，整板平面线长缩短 0.077 mm，过孔从 196 降至 191。全板最远回流由 72.9 降至 63.8 mil，DP17 自身的最远回流从 36.7 增至 59.5 mil。这个取舍在页面“有局部指标增加”中可逐对查看。

[局部修复过程](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.5.html#repair)中，前四档因约束冲突失败。最后一档同时调整 5 对差分线、2 条普通信号和 1 个回流地孔。13 处线孔冲突分成 4 组，更新 102 段走线、11 个孔位。保持 VBUS_5V、VCC_3V3 和 USBOC2 不动。最小间距 12.502 mil，高于测试目标 0.002 mil。这一点余量仅作算法验收，不宜按生产公差解读。

[定位 DP19 地孔](file:///E:/HomeProject/free-router/runs/regions-20261213/regions-12.5.html#stitch-1)能切换查看其 1.873 mil 位移。局部调整前后，这一处回流从 63.936 缩短到 63.780 mil，22 处回流共 8 处缩短、其余保持。与更早的严格重布相比，各对取舍另计。[12.50 mil 走线](file:///E:/HomeProject/free-router/runs/regions-20261213/compact12.5/tracks.json) · [12.50 mil 独立复核](file:///E:/HomeProject/free-router/runs/regions-20261213/checked-compact12.5.json) · [12.40 mil 独立复核](file:///E:/HomeProject/free-router/runs/regions-20261213/checked-compact12.4.json)

整板走线长度按各层线段中心线求和，不计孔壁。点对点差分总长及两端累计差计入叠层中的孔壁。换层次数按每根导体分别计，19 对点对点与 DP20 镜像分支分开统计。两次布线的 12 项选择指标包含孔数、平面铜长、点对点差分总长与换层次数、最远回流、最大端到端差、最大分支差、最大串联通道差、最大换层点累计差、最大分层差、中段未耦合总长和未配对过孔数。

## 仍允许自动移件时

[12 mil 主方案](file:///E:/HomeProject/free-router/runs/regions-20261213/inspect-auto12.html#envelope)与上一版铜线哈希相同。自动将 CTX9 和 CTX10 分别向左移 24 mil，最小间距 12.101 mil，最远回流 60.2 mil。[12.25 mil 方案](file:///E:/HomeProject/free-router/runs/regions-20261213/inspect-auto12.25.html#envelope)保持相同移件量，最小间距 12.351 mil，最远回流 60.5 mil，整板多走 0.608 mm。两版均 191 孔，19 对点对点端到端最大长度差 0.001018 mm。DP20 的分支差最大为 0.773128 mm，项目限值 1.27 mm。详见[同源输入比较](file:///E:/HomeProject/free-router/runs/regions-20261213/metrics-layout.json)。

[固定布局 12.15 mil 自动恢复](file:///E:/HomeProject/free-router/runs/regions-20261213/inspect-fixed12.15.html#envelope)仍保留前两轮普通信号无法接通时的恢复路径，铜线哈希与此前已复核的结果相同。

## 自主决策和复核

1. [自适应路由](file:///E:/HomeProject/free-router/free_router/route_pairs.py)先按常规方式构造，遇到参考间距冲突时优先联合调整。首轮受阻后从原始输入严格重布。若首轮有普通信号受阻且严格版已布通地参考空板，工具可以用第三轮构造尝试寻找更优解。前两轮都无解时，仅在存在相同阻挡信号的条件下尝试恢复。每轮使用原搜索预算。第三轮将搜索用附加间距暂取小于目标的最近整数 mil，最终按输入目标全面复查。部分布线输入和仅缩短模式不进入这一分支。
2. [分组求解器](file:///E:/HomeProject/free-router/free_router/reference_fit.py)把差分对与普通网络当作节点，每个间距不足的线段和过孔构成一条边。按传递关系合并相交组，前面组的铜线对后面组可见。整批成功才能提交。上限为全板 24 处冲突，每组 180 段线、321 个变量，全批合计最多 4096 个单纯形迭代预算单位。单层点对点和使用两个信号层、成对换层且地参考明确的点对点允许等量缩短。锁定对象和不符合移动条件的对象提供固定障碍边界。
3. 前四档沿用转角与孔位每轴 4 或 8 mil 的位移范围。第五档允许联合移动本次布线中由普通信号节省孔数而新增的孤立回流地孔。要求有唯一来源、不承担其他网络的最近回流、未锁定，且孔环全程受原始平面多边形约束。每段可缩短量仍受线宽限制，额外预留 0.02 mil。对不超过 128 个变量的子问题增加缩短走线的目标项。所有原冲突必须消除，每个新位置重查接触、间距、过孔、覆盖、长度、耦合、换层序列与完整连通。
4. [比较器](file:///E:/HomeProject/free-router/free_router/reference_choice.py)只比较同布局、同网络目标和同通道的已布通候选。12 项整板指标任一变差就保留严格版。候选还须减少孔数或至少缩短 0.1 mm。冻结检查失败时，[导出流程](file:///E:/HomeProject/free-router/free_router/pair_job.py)只取回匹配摘要的严格版并重新检查。检查记录损坏时停止导出。
5. [独立还原冲突](file:///E:/HomeProject/free-router/bench/audit_prefix_fit.py)核对组成员、位移、地孔来源、原铜线摘要和覆盖。[整板对照复核](file:///E:/HomeProject/free-router/bench/audit_reference_choice.py)从保留的严格版铜线重测 12 项指标。比较页还要求另一次严格求解与备用铜线哈希一致。离线验收包含原始导入、端点配准和铜体接触三种检查。本表六档均通过独立复核，三种检查的未连和违规数均为零。嘉立创 EDA 在线工程未修改，原生覆铜、原生 DRC、阻抗和实际时延仍待验证。

## 复跑

在仓库根目录的 PowerShell 中运行。将目标改到其他数值时先使用新输出目录。关闭联合调整、恢复和自动择优可加 `--no-reference-fit`。对照示例使用本机已归档的相同输入和独立复核文件。

```powershell
$ErrorActionPreference='Stop'
$root = "runs/regions-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$name = 'fixed12.25'
$out = "$root/$name"
$review = "$root/checked-$name.json"
if(Test-Path -LiteralPath $out) {throw "existing output"}
python -Bu -m free_router route-pairs --work $fixture --reference-gap 12.25 --adaptive-reference --budget 120000 --placement-limit 0 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
$prior='runs/gap-sweep-20261213'
$arch='runs/cumulative-20261213'
python -B -m bench.trial_view --routed $out --review $review --layer-z $z --strict "$prior/adaptfixed12p25" "$prior/checked-adaptfixed12p25.json" --out "$root/choice.html"
if ($LASTEXITCODE) {throw "Whole route comparison failed"}
python -B -m bench.trial_view --routed $out --review $review --compare "$arch/fixed12" "$arch/checked-fixed12.json" --out "$root/regions.html"
if ($LASTEXITCODE) {throw "Geometry comparison failed"}
```

[四层与六层回归用例](file:///E:/HomeProject/free-router/tests/test_reference_regions.py) · [冻结导出与回退测试](file:///E:/HomeProject/free-router/tests/test_clearance_review.py) · [上版局部求解的历史记录](file:///E:/HomeProject/free-router/docs/joint-reference-fit.md)
