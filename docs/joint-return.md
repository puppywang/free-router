# 三对差分线联合重布与地孔联动

在 55 × 55 mm 六层 VL822 上，工具识别出不同行进方向、不同层的两个阻挡者，连同 SSRX0 一起重布。12.50 mil 档的 104 个网络全部接通，SSRX0 最远回流由 53.18 降至 **35.99 mil**，低于同一空板严格重布的 36.66 mil。器件位置沿用自动微调 CV14 后的结果。没有修改在线工程。

[查看重布前后与两个局部](file:///E:/HomeProject/free-router/runs/weave-20261213/review-12.5.html) · [查看前一步的器件移动](file:///E:/HomeProject/free-router/runs/guard-20261213/bypass-12.5.html#DP12) · [打开最终铜线](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.5/tracks.json) · [冻结检查](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.5/physical/report.json)

[从空板自动运行的选择记录](file:///E:/HomeProject/free-router/runs/weave-20261213/cold12.5/selection.json)中，DP12、DP17 均低于严格版基线，未解决目标为 0。12.50 mil 这次复跑输入撤去 104 网布线并隐藏 132 段线、65 个过孔提示。初始布线、移件、联合重布三个阶段的六个导出文件均与分步运行逐字节一致。[本次最终快照](file:///E:/HomeProject/free-router/runs/weave-20261213/cold12.5/joint/) · [交互验收页](file:///E:/HomeProject/free-router/runs/weave-20261213/cold12.5/comparison.html)

## 复核结果

回流距离按换层孔中心至最近可用参考地孔或通孔焊盘中心计。下表的基线来自各档独立严格重布。参考间距是差分线至异网非地过孔的八边形铜边距离，排除同一差分对。

| 参考间距要求 / 实测最小值，mil | SSRX0 最远回流，mil | 严格版基线，mil | 全板最远回流，mil | 整板走线减少，mm | 结果 |
| --- | --- | ---: | --- | ---: | --- |
| 12.50 / 12.502 | 53.179 → 35.993 | 36.659 | 63.780 → 62.104 | 0.028 | [对照](file:///E:/HomeProject/free-router/runs/weave-20261213/review-12.5.html) · [报告](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.5/report.json) |
| 12.40 / 12.402 | 53.172 → 35.993 | 36.654 | 63.780 → 62.104 | 0.028 | [对照](file:///E:/HomeProject/free-router/runs/weave-20261213/review-12.4.html) · [报告](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.4/report.json) |
| 12.25 / 12.250 | 50.409 → 36.112 | 36.243 | 63.936 → 62.051 | 0.143 | [对照](file:///E:/HomeProject/free-router/runs/weave-20261213/review-12.25.html) · [报告](file:///E:/HomeProject/free-router/runs/weave-20261213/push12.25/report.json) |

三档各有 192 个过孔，比移件后增加 1 个地孔，比严格版少 4 个孔。22 处回流中 4 处缩短，18 处不变。DP12 保持 26.0605 mil，严格版为 26.7553 mil。三种冻结检查（原始导入、端点配准、铜体接触）均为零违规、零未连。地平面在 1 mil 和 2 mil 网格模型下均连通。原有 9 个焊盘内钻孔保持不变。

19 对点对点差分均换层对称，含孔壁的端到端最大长度差为 0.102259 mm，中段失耦总长为 0。五条串联通道的最大差为 0.102259 mm，项目限值为 0.127 mm。镜像分支 DP20 的最坏路径差为 0.773128 mm，使用单独的 1.27 mm 约束。SSRX0 在换层处的最大累计长度差仍有 0.671808 mm，这个局部指标应与端到端差值分开看。

### 12.50 mil 档的代价

| 差分对 | 每根线变化，mm | 同层标称间距平行长度，mm | 动作 |
| --- | ---: | --- | --- |
| DP17 / SSRX0 | −0.08139 | 22.4964 → 22.4972 | 合并底层相反方向的折弯，保留两端换层位置 |
| DP14 | −0.02867 | 20.2373 → 20.2566 | 顶层退让，四个调长弯重新分配为三个 |
| DP19 | +0.09610 | 10.6303 → 10.6987 | 底层两线共同绕行，斜段按间距修正 |

SSRX0 负端第二处换层距新地孔 24.6853 mil，原距 53.1788 mil。另一处通过联动两个原有地孔，距离从 36.6132 降到 35.9926 mil。新孔沿用 18 / 8 mil 的外径和钻孔。地孔联动同时改善 DP19 和 HSD0+。对照图中的青、橙、紫三色按差分对着色，右侧可切换可见层。

## 工具和边界

1. [自动流程](file:///E:/HomeProject/free-router/bench/route_with_returns.py)先用空板完成自适应参考间距布线。原设计和通道清单只交给复核程序。若有严格版回流目标，先尝试[移件](file:///E:/HomeProject/free-router/free_router/return_bypass.py)，仍有目标未满足时调用[多对联合搜索](file:///E:/HomeProject/free-router/free_router/joint_return.py)。各阶段独立存档，未找到受支持的改进时保留上一阶段。未恢复目标会列入选择记录并返回非零退出码。
2. [路径生成](file:///E:/HomeProject/free-router/free_router/paired_bends.py)从焊盘和过孔之间的线段邻接关系构造局部坐标。当前支持一个带反向折弯的成对入孔段、一对同层分叉走线、一对异层横穿走线。横穿对的内侧允许梯形调长。搜索在 0.125 mil 网格枚举孔位，每次最多评估 256 个组合。所有线段按 45° 或直线生成。
3. [地孔联动](file:///E:/HomeProject/free-router/free_router/stitch_push.py)追踪本次布线和换孔产生的独立地孔，按 0.25 mil 步进试移。一次至多移动三个孔，各自位移不超过半个孔外径。遇到不属于本次布线的障碍时放弃这一方向。每个换层点的精确回流距离均不得增加。
4. [导出复核](file:///E:/HomeProject/free-router/bench/joint_return.py)从最终铜线重算端点、双向换层累计差、走线层、同层平行长度、失耦、串联通道、连接器分支和参考覆盖。每根允许增长至多 0.5%，全板线长不得增加。平行长度按标称线距加线宽所得的中心距 ±0.5 mil 统计。冻结检查通过后才发布输出。
5. 现阶段每次流程最多自动微调一颗旁路电容、重布一组三对通道。三档来自同一块板。在其他走线拓扑和板型上的适用性仍需验证。最小间距余量仅 0 至 0.002 mil，投板前仍需在编辑器重铺铜和原生 DRC，并按实际叠层验证阻抗、时延及信号质量。

## 一次从空板复跑

在仓库根目录运行，输出目录必须尚未创建。示例使用现有归档和检查工具。

```powershell
$ErrorActionPreference='Stop'
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
python -Bu -m bench.route_with_returns --work $fixture --source $source --layer-z $z --channels $channels --reference-gap 12.5 --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out "runs/replay-joint-12p5"
```

[测试](file:///E:/HomeProject/free-router/tests/test_joint_return.py)包含旋转、镜像、线段乱序、端点反转、差分对改名、锁网、未授权移孔、回流目标与冻结记录复查。另有一项仅用于几何搜索的测试，向顶层和底层各增加一个障碍，强制改变绕行入口与调长段位置。该测试不改动交付板。
