# 差分对与邻近过孔的局部联合调整

本文记录三参与者版本。新版已取消全板三个参与者的上限，加入[分组求解、回流地孔联动与整板择优](file:///E:/HomeProject/free-router/docs/regional-reference-fit.md)。下方 12.25 和 12.50 mil 的严格重布结果作为历史对照。

55 × 55 mm 六层 VL822 的固定布局在 12 mil 下，从空板布通 104 网。原来的严格重布结果为 196 个过孔、最远回流 72.1 mil。现在只调整 SSRX0 的 16 段走线和 2 个信号孔，整板 191 个过孔、最远回流 63.9 mil。两根信号的孔位各平移 0.69 mil，TX0 以及其余网络保留原有铜线。SSRX0 与 TX0 之间的间距由 11.510 增到 12.200 mil，修复后全板最小值为 12.101 mil。

[定位冲突并切换修复前后](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/compare-fixed12.html#repair) · [最终线孔间距](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/inspect-fixed12.html#envelope) · [固定布局走线](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/fixed12/tracks.json) · [独立验收](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/checked-fixed12.json)

## 主方案与压力测试

首选仍为[允许移件的 12 mil 版](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/inspect-auto12.html#envelope)。工具把 CTX9、CTX10 各向左移动 24 mil，最远回流 60.2 mil。固定布局的最远回流为 63.9 mil，且 19 对点对点信号端到端最大长度差从 0.001018 增至 0.102259 mm。两版 DP20 镜像分支另计，最大差 0.773128 mm，限值 1.27 mm。

前五组均由工具从空板独立布通。复核读回每组的实际铜线、元件位置、通道和过孔，并对照三种冻结导入检查。104 网全部接通，三种检查均为零未连、零违规。所有间距均按同一套保守八边形包络从铜边起算，排除地孔与同一差分对内的孔。

| 输入与目标 | 常规布线最小值，mil | 新版最终最小值，mil | 额外调整 | 孔数 | SSRX0 最大累计差，mm |
| --- | ---: | ---: | --- | ---: | ---: |
| [允许移件，12](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/metrics-auto12.json) | 12.101 | 12.101 | 保留原铜线 | 191 | 0.6908 |
| [固定布局，12](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/metrics-fixed12.json) | 11.510 | 12.101 | 16 段、2 孔 | 191 | 0.6718 |
| [三组错位，9.35](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/compare-joint935.html#repair) | 8.591 | 9.400 | 10 段、0 孔 | 193 | 0.9407 |
| [五组错位，9.35](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/compare-five935.html#repair) | 8.549 | 9.400 | 14 段、0 孔 | 191 | 1.0566 |
| [五组错位，12](file:///E:/HomeProject/free-router/runs/joint-fit-20261213/metrics-five12.json) | 12.101 | 12.101 | 保留原铜线 | 191 | 0.7008 |

三次修复都只改动 SSRX0 的正负两根线，保持各自的层序、各层带符号长度差、端到端长度及铜线总长。固定布局的 22 处回流中有 2 处缩短，其余不变。SSRX0 两根线从各自起点到每组换层点的累计长度差均未增加，原有 12 组近标称节距的平行线段全部保留。其余两组输出和常规模式的走线文件 SHA-256 完全相同。

## 进一步收紧间距

以下值是算法压力测试。板材、原生覆铜和传播延迟仍需单独验证。更大的间距目标会改变搜索路径，可能造成新的绕行或不同的布局选择。

| 布局 | 目标，mil | 最小值，mil | 过孔 | 最远回流，mil | 点对点最大差，mm |
| --- | ---: | ---: | ---: | ---: | ---: |
| [允许移件](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptauto12p15.html#envelope) | 12.15 | 12.168 | 191 | 60.4 | 0.001018 |
| [固定布局，自动恢复](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-recovered12p15.html#local-2) | 12.15 | 12.168 | 191 | 63.9 | 0.102259 |
| [固定布局](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptfixed12p25.html#envelope) | 12.25 | 12.351 | 196 | 72.2 | 0.102259 |
| [固定布局](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptfixed12p5.html#envelope) | 12.50 | 12.582 | 196 | 72.9 | 0.102259 |
| [固定布局](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptfixed13.html#repair) | 13 | 13.051 | 192 | 66.3 | 0.102259 |
| [允许移件，未移件](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptauto13.html#envelope) | 13 | 13.051 | 192 | 66.3 | 0.102259 |
| [五组错位](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-adaptfive13.html#envelope) | 13 | 13.250 | 186 | 65.0 | 0.000869 |

[允许移件输入的三档比较](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-auto-targets.json)中，13 mil 的结果与禁止移件时铜线一致。[五组错位输入的两档比较](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-five-targets.json)中，13 mil 版比 12 mil 版少 5 个过孔、少走 11.204 mm，地孔均为 86 个，差分孔均为 22 个。最远回流由 61.1 增至 65.0 mil。不同的错位输入不能直接当成主板的同布局对照。

### 前两轮失败后恢复 12.15 mil

[此前失败记录](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/adaptfixed12p15/report.json)显示普通构造与严格构造在固定布局上都遇到普通信号 `$1N6372` 无法接通。[新路由报告](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/recovered12p15/report.json)保留了两轮失败的原因。第三轮以 12 mil 构造出连通的候选，再以原要求 12.15 mil 对照整板。工具将 DP17、DP19 和 REXT 引线 `$1N6248` 合并求解。确定需要调整的是 18 段线和 3 个过孔。

- [顶层 REXT 附近](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-recovered12p15.html#local-1)的信号孔沿既有 45° 斜线移动 0.352 mil，间距从 12.101 提至 12.350 mil。U1.47 到 REXT.1 的孔壁与平面长度合计仍为 4.118838 mm。
- [底层 SSRX0 附近](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-recovered12p15.html#local-2)的两个信号孔分别平移 0.84 mil，间距从 11.510 增至 12.350 mil。全板孔数与总线长不变。最终[全板最窄点](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/inspect-recovered12p15.html#envelope)在 SSRX1− 靠近 HSD1+ 的位置。
- [走线及孔位](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/recovered12p15/tracks.json)通过[独立复核](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/checked-recovered12p15.json)与[二次复核](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/recheck-recovered12p15.json)。两次复核内容相同。历史试放点按构造时的约束还原，保留到最终的过孔按原目标检查。可对照[固定布局五档指标](file:///E:/HomeProject/free-router/runs/gap-sweep-20261213/compare-fixed-targets.json)。

## 自动决策与保护条件

1. [路由入口](file:///E:/HomeProject/free-router/free_router/route_pairs.py)在开启 `--adaptive-reference` 时检查完整输出。常规构造符合目标即保留。若存在冲突，先尝试小范围联合调整。适用于从空板重建的地参考走线。每次最多处理三个参与者、24 处线段与过孔冲突、180 个参与线段。
2. [联合求解](file:///E:/HomeProject/free-router/free_router/reference_fit.py)按网络归属和实际接触关系选出相邻差分对与普通信号。共享的线性模型把原间距缺口和两侧位移放在同一组不等式里。求解按每轴 4、8 mil 两档限制转角与孔位移动，在消除全部缺口的同时惩罚不必要的移动。预算以 4096 次单纯形迭代为上限。候选会依次尝试 0.200、0.025、0.002 mil 的局部额外间距。最终仍逐一核对整板目标。
3. 只移动对称换层、使用两个走线层且同一地参考的点对点对。优先保持两端各两段线不动。限制累计长度差、分层差、节距和平行段总覆盖，校验铜接触、孔壁长度、钻孔间距、回流和通道总长。普通网只允许未保护、两个端点、单一过孔的直通引线沿共线方向滑动，限制其两端电气路径保持等长。锁定网络不移动。
4. 局部修复无解时，从原空板以严格八边形约束再试。若两轮均未布通且有相同的受阻普通信号，允许再做一轮构造，把这项附加搜索间距暂设为低于目标的最近整数 mil。原始编辑器间距、锁定条件和其他规则不变。只接受完整恢复目标后重新通过验收的结果。每轮使用原预算，最多三轮。检查记录损坏时停止导出。使用 `--no-reference-fit` 可回到[上一版整板重试策略](file:///E:/HomeProject/free-router/docs/reference-envelope.md)。
5. [反向复核](file:///E:/HomeProject/free-router/bench/audit_prefix_fit.py)还原每个改动、验证前序铜线哈希并重算全部原始冲突与修复位置。再由[整板检查](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)独立枚举最终线孔组合，验证完整间距、连通、平面和三份冻结报告。当前结果均为离线候选，在线工程未改动。
6. [四层回归样例](file:///E:/HomeProject/free-router/tests/test_reference_fit.py)中两对相向折弯的信号有 8 处冲突，固定任一对都会无解，联合调整两对后全部消除。另覆盖反向线段、普通孔滑动、分叉、锁定、预算、未恢复原目标、几何篡改和回退隔离。

## 在本机复跑固定布局

从仓库根目录的 PowerShell 运行。保留原有的空板输入、层高和冻结工具。示例用同一布局此前常规模式的归档结果作对照。

```powershell
$root = "runs/joint-fit-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/cumulative-20261213'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$name = 'fixed12'
$out = "$root/$name"
$review = "$root/checked-$name.json"
$old = "$archive/$name"
$prior = "$archive/checked-$name.json"
python -Bu -m free_router route-pairs --work $fixture --reference-gap 12 --adaptive-reference --budget 120000 --placement-limit 0 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.compare_signal_trials --layer-z $z --label normal --trial $old $prior --label adaptive --trial $out $review --out "$root/metrics-$name.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
python -B -m bench.trial_view --routed $out --review $review --compare $old $prior --out "$root/compare-$name.html"
```

复现第三轮自动恢复时只把路由命令中的目标改为 `--reference-gap 12.15`，并使用新的输出目录。该输入在第三轮恢复出的临时铜线恰好与常规 12 mil 的归档结果哈希一致，便于直接生成同位置对照图。其他输入可以省略 `--compare $old $prior` 单独查看最终结果。
