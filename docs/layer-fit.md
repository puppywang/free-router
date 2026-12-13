# 差分对分层长度与回流孔联合优化

推荐 [55 × 55 mm 六层 VL822 自动布局版](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-auto12.html#DP17)。工具从无走线、无过孔的输入自动接通 104 网，调整 CTX9、CTX10 各向左 24 mil。最终为 1,301 段走线、191 个过孔。全程没有为某个位号、网络名或板上坐标设置特例。

[主方案输出目录](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/auto12) · [独立复核](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/checked-auto12.json) · [HSD3](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-auto12.html#DP12) · [TX0 电容前段](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-auto12.html#DP19)

## 同一输入前后比较

每行以启用这一步之前的同一份铜线为基准。原样、注册落点、实体落点三种冻结导入均为零未连、零违规。复核还重新检查了钻孔、显式铜连接、1 mil 和 2 mil 网格的平面连通性。全部 19 对点对点线路换层对称，未发现中段失耦或缺失回流。

| 布局和异网线孔目标 | 分层差合计，mm | 整板走线缩短，mm | 最小圆形 / 八边形间距，mil | 过孔 | 点对点最大总长差，mm |
| --- | ---: | ---: | ---: | ---: | ---: |
| [允许移件，12 mil](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/metrics-auto12.json) | 2.0745 → 1.9520 | 2.2055 | 12.168 / 12.101 | 191 | 0.001018 |
| [固定布局，12 mil](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/metrics-fixed12.json) | 2.3256 → 2.2284 | 1.9906 | 12.168 / 11.510 | 191 | 0.102259 |
| [三组电容错位，9.35 mil](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/metrics-joint935.json) | 2.0915 → 2.0243 | 1.3243 | 9.400 / 8.591 | 193 | 0.027738 |

线孔目标按差分线到异网非地过孔的边缘距离计。[固定布局](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-fixed12.html#DP17)和[多组错位](file:///E:/HomeProject/free-router/runs/stitch-fit-20261213/compare-joint935.html#DP19)原来就有八边形保守估算低于目标的情况，本轮仍然存在。第一行两种估算均达标。第一版试验将主方案两种间距压到了 12.002 mil，增加局部留量后恢复到原来的 12.168 和 12.101 mil。

## 主方案的长度与回流

分层差定义为各信号层 P、N 平面铜长差绝对值之和的一半。总长差按端点之间的实际导体路径计算，包含孔壁。不同层的长度差可相互抵消。

| SSRX0 每根线 | 顶层，mm | 底层，mm | 两次孔壁，mm | 总长，mm |
| --- | ---: | ---: | ---: | ---: |
| P 优化前 | 21.4186 | 11.1660 | 3.0068 | 35.5913 |
| N 优化前 | 22.2204 | 10.3641 | 3.0068 | 35.5913 |
| P 优化后 | 20.6013 | 11.1626 | 3.0068 | 34.7707 |
| N 优化后 | 21.3163 | 10.4476 | 3.0068 | 34.7707 |

- SSRX0 两线均为顶层、底层、顶层，分层差从 0.8019 降至 0.7150 mm，下降约 10.8%。单独优化信号线和信号孔时每根缩短 0.6435 mm，再允许一颗地孔移动 4.828 mil 后，每根合计缩短 0.8206 mm。四个换层点到最近地孔或接地通孔的最远距离从 54.67 缩至 52.96 mil。
- HSD3 每根缩短 0.2821 mm，分层差从 0.7754 降至 0.7682 mm。DP19 分层差从 0.4641 降至 0.4356 mm，总长保持不变。三对合计改动 70 段线、7 个信号孔和 1 个地孔。22 个换层点到最近回流点的距离中 6 处缩短，16 处不变，最远仍为 66.5 mil。
- 取原来同层平行、中心距在目标节距上下 0.5 mil 内、沿线投影重叠至少 0.01 mil 的 P/N 线段组合。三对共 27 组，全部保留重叠，节距最大变化小于 0.000001 mil。SSRX0 的 12 组投影重叠长度合计由 24.0818 降至 23.5416 mm。该值统计线段组合，用于几何复核。
- 19 对点对点、5 条跨串联电容的 TX 通道最大总长差均为 0.001018 mm。USB-C 镜像分支 DP20 最差 0.773128 mm，按该分支独立的 1.27 mm 限值审查。

## 搜索过程

1. [联合优化](file:///E:/HomeProject/free-router/free_router/layer_fit.py)在空板布通、器件位置确定、普通网和回流孔置换完成后运行。逐对选择已有对称换层、使用两个信号层、没有中段失耦和未配对孔、分层差至少 0.05 mm 的点对点差分对。端点、分支、保护网络和锁定网络保持不动。已有布线的输入跳过本阶段。
2. 每个可动顶点有横纵两个变量。保留每段方向和最短可用长度，将同层接近目标节距的平行段限制为等量横移，P 和 N 总长变化相等且不增。目标是减小原来差值最大那层的长度差，同时以 0.02 的权重奖励两线等量缩短。用分离轴约束异网间距，以内接十六边形限制成对孔距和最近回流距离。差分线与非地异网过孔之间尽量在所需间距外预留 0.25 mil，原余量更小时以原投影为限。
3. [地孔选择](file:///E:/HomeProject/free-router/free_router/fit_stitch.py)先固定地孔求解。随后允许本轮生成、归属唯一、未接地线或焊盘、其他信号未依赖的最近地孔联动。根据各地层铜皮外缘和开窗边界，沿孔心到边界最近点的方向为整个焊环留出空间。候选必须再次通过焊环、估算覆铜、通孔和地平面连通性检查。有固定解时，联动方案须保持长度和分层差均不变差，且每根再缩短超过 0.01 mm 或两位小数的分层差再降低超过 0.015 mm。
4. [线性求解器](file:///E:/HomeProject/free-router/free_router/linear_move.py)先消去齐次等式，再从原板对应的零位移出发，用单纯形法和 Bland 规则求解。依赖 NumPy。每个模型至多 64 个可动顶点、16,384 条不等式，单轴位移依次尝试 16、8、3 mil，候选缩放系数为 1、0.875、0.5。预算小于 512 时跳过，每板最多接受 6 对，至多分配 8,192 次换基，每个模型最多 384 次。
5. [反向复核](file:///E:/HomeProject/free-router/bench/audit_layer_fit.py)从导出的线段和孔位还原前一阶段铜线并核对 SHA-256，复算每层长度、过孔顺序、孔壁长度、串联通道、所有参考点距离和地孔归属。不调用优化器重新生成答案。整板冻结检查失败时，[任务执行器](file:///E:/HomeProject/free-router/free_router/pair_job.py)会尝试恢复上一版并重新检查。

这一步保持走线拓扑和各线段方向。两层指同一对实际经过的信号层数，整板可以是四层或六层。暂不处理三层以上的信号路径、镜像分支的几何调整、需要跨不同参考网络的回流。估算覆铜和距离属于几何检查。最终阻抗、串扰、传播时延和眼图仍需叠层参数、仿真或实测。此轮未回写在线工程，嘉立创 EDA 重铺铜和原生 DRC 待验证。

## 在本机复跑

为复现这一版，命令已关闭后续的[换层走线重构](file:///E:/HomeProject/free-router/docs/transition-fit.md)和[换层点累计差优化](file:///E:/HomeProject/free-router/docs/prefix-fit.md)。在仓库根目录用 PowerShell 运行。以下依赖本机归档的空板、原始数据、层高、串联通道清单、引导版 JAR 和 DSN 转换脚本。路由器从输入文件发现通道，独立复核另读清单。需要在每次运行时使用新的输出目录。若要关闭本阶段，在布线命令添加 `--no-layer-fit`，随后只做复核和指标比较。

```powershell
$root = "runs/layer-replay-$(Get-Date -Format yyyyMMdd-HHmmss)"
$archive = 'runs/reuse-20261212'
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
python -Bu -m free_router route-pairs --no-prefix-fit --no-transition-fit --work $fixture --reference-gap 12 --budget 120000 --placement-limit 2 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Route failed' }
python -Bu -m bench.audit_pair_trial --source $source --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.compare_signal_trials --label original --trial $old $prior --label joint --trial $out $review --out "$root/metrics-$name.json"
if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
python -B -m bench.trial_view --routed $out --review $review --compare $old $prior --out "$root/compare-$name.html"
```

固定布局使用 `fixed12` 和 `--placement-limit 0`。多组扰动输入改用 `joint935`、`input-joint` 和 `--reference-gap 9.35`，保留两次布局尝试。更改名称后再计算输出和归档路径。归档的四组指标中，`original` 是优化前，`first` 是未留异网间距余量的试验，`guarded` 是固定地孔解，`joint` 是允许与地孔联动的最终解。复跑命令只比较首尾两组。

[回归测试](file:///E:/HomeProject/free-router/tests/test_layer_fit.py)包含四层独立样例、与枚举交点核对的 40 个小型线性规划、穿过两个地层的开窗约束、共用地孔排除、锁定网络、预算和记录篡改。四层样例中原分层差为 0.30 mm，调节后为零，两线总长仍一致。

```powershell
python -B -m unittest discover -s tests -p test_layer_fit.py -v
python -B -m unittest discover -s tests -q
```
