# 自动布线后的回流优化

55 × 55 mm 六层 VL822 从横移输入空板自动布通 104 网，过孔保持 191 个，最远回流距离从 82.0 降至 66.5 mil。H723 和 RC4 AIO 的四层样例需要经电容跨接不同参考网络，工具按实际接入铜线优化。三板都复用同一套间距、钻孔和冻结导入检查，选择孔位的策略取决于参考网络。

## 六层板的同网回流

[最远换层点](file:///E:/HomeProject/free-router/runs/reuse-20261212/layers-auto12.html#returns) · [LED4 改道](file:///E:/HomeProject/free-router/runs/reuse-20261212/layers-auto12.html#reuse-LED4) · [SSRX0 路径](file:///E:/HomeProject/free-router/runs/reuse-20261212/layers-auto12.html#DP17) · [独立复核](file:///E:/HomeProject/free-router/runs/reuse-20261212/checked-auto12.json)

| 相同输入的前后对照 | 回流最远值，mil | 过孔 | 点对点最大长度差，mm | 保守八边形间距，mil |
| --- | ---: | ---: | ---: | ---: |
| [12 mil，允许移件](file:///E:/HomeProject/free-router/runs/reuse-20261212/compare-auto.json) | 82.0 → 66.5 | 191 | 0.001018 | 12.101 |
| [12 mil，禁止移件](file:///E:/HomeProject/free-router/runs/reuse-20261212/compare-fixed12.html#returns) | 72.3 → 64.0 | 191 | 0.102259 | 11.510 |
| [9.35 mil，多组错位](file:///E:/HomeProject/free-router/runs/reuse-20261212/compare-joint935.json) | 55.9 → 55.9 | 193 | 0.027738 | 8.591 |

各行输入和允许的布局调整不同。12 mil 指差分线到异网非地过孔的边缘距离目标，两份 12 mil 结果的圆形间距下限均为 12.168 mil。固定布局和 9.35 mil 对照各有八边形近似间距低于所设目标的情形，推荐第一行。三组原样、注册落点、实体落点冻结检查均为零未连、零违规。

自动布局将 CTX9 和 CTX10 各向左移 24 mil。两条普通信号 `$1N6602`、`LED4` 各少用一个过孔，计入孔壁后分别由 4.760681 缩至 4.641272 mm、24.406661 缩至 24.395374 mm。两个新地孔使 22 个换层点中 3 个距离缩短，19 个不变。第三组未找到合适的置换，保留了原解。

- 19 对点对点与 5 条跨串联电容的 TX 通道最大长度差均约 0.001018 mm。镜像分支 DP20 的最大差为 0.773128 mm，按该分支的 1.27 mm 约束单独检查。
- SSRX0 两根线计入孔壁后均为 35.59132 mm，每根有两次换层，顺序均为顶层、底层、顶层。每根的孔壁合计 3.0068 mm。[分层复核](file:///E:/HomeProject/free-router/runs/reuse-20261212/compare-layers.json)显示顶层 P / N 铜长为 21.4186 / 22.2204 mm，底层为 11.1660 / 10.3641 mm。分层差是每层两线长度差的绝对值之和的一半，仍有 0.8019 mm。两层差值方向相反，使总长近似相等。
- [寻路实现](file:///E:/HomeProject/free-router/free_router/return_exchange.py)仅改动本轮生成、未受保护、分居两面且原有两个同规格过孔的普通双端网络。两端轮流起搜并改变网格步长，要求平面铜长和计入孔壁的端到端长度均变短。每次省下的孔数用于同一地网参考面的回流孔，检查完整焊环、覆铜、间距、钻孔与最远回流距离。每板最多 4 次置换和 64,000 次检查。
- [复核程序](file:///E:/HomeProject/free-router/bench/audit_return_exchange.py)从最终铜线反向重建，核验原始摘要、信号路径、孔位、回流覆盖以及未参与的网络。冻结检查失败时退回置换前候选。可用 `--no-return-exchange` 单独关闭此步。

## 四层板的跨网回流

同一个换层点关联电容两端，分别测量从换层孔到电容每端首个镀通接点的平面直线距离，以及从该焊盘沿显式铜线到对应接点的引线长度。两项均按项目的 150 mil 上限检查。以下每板各有 5 个换层点、10 项距离。

| 项目 | 缩短项数 | 最远距离，mil | 全板过孔 | 未改动线段 |
| --- | ---: | ---: | ---: | ---: |
| [H723](file:///E:/HomeProject/free-router/runs/feeds-20261213/compare-h.html#feed-C16.1) | 7 / 10 | 147.64 → 138.90 | 198 | 1,132 |
| [RC4 AIO](file:///E:/HomeProject/free-router/runs/feeds-20261213/compare-rc.html#feed-C10.1) | 1 / 10 | 139.43 → 139.43 | 219 | 1,136 |

H723 的 C25.2 最远接入由 147.64 缩至 126.45 mil。C16.1 的孔位受到底层电源走线阻挡。工具沿平行的两个 45° 斜段平移中间直线 6 mil，保持电源线宽、总长度和固定端点，释放出新的接入位置。C16.2 共用供电支路，保持原样。RC4 的 C25 同时服务两组总线的四处换层，候选会使部分接入变远，工具只调整 C10.1，其引线从 57.98 缩到 30.99 mil，SWCLK 对应接入距离从 109.97 缩到 89.79 mil。

[接入孔搜索](file:///E:/HomeProject/free-router/free_router/clock_access.py)只替换独立的单焊盘单过孔铜线。候选要缩短引线，并保证共用同一焊盘的所有换层点距离均不增加。孔位移限制为 40 mil。直接寻路无解时，[电源线平移](file:///E:/HomeProject/free-router/free_router/feed_shove.py)最多复试 8 次，只允许实际挡孔、未固定、无中间支路的普通电源直线。可用 `--no-feed-shove` 禁止平移，或用 `--no-refine-feeds` 关闭整步可选调整。两种开关都保留原有强制回流检查。

[独立复核程序](file:///E:/HomeProject/free-router/bench/audit_feeds.py)检查每个换层点、过孔索引、孔径及未改变铜线的逐段计数，并核实电源线平移前后端点和总长。审计时还重放布线候选与冻结导入证据。对于同布局、同种子，使用[前后对照程序](file:///E:/HomeProject/free-router/bench/compare_feeds.py)生成数据和交互图。

四层板原尺寸冻结检查须零未连、零违规。机械孔放大模型另与空板逐对核对，原空板即有 4 条孔距告警。开关供电距离仍有 H723 的 4 项和 RC4 的 5 项超过项目参考值。以上数据是离线几何检查，未写入在线 LCEDA 工程。投板前仍需在编辑器重铺铜、运行原生 DRC，结合实际叠层复核阻抗与时序。

## 落点与失败回退

H723 的 C1.2 在编辑器记录与 DSN 接触点之间相差 0.04 mil。用编辑器记录生成新引线会触发悬空线告警。对同一份冻结输入仅校正到 DSN 引脚原点，告警消失。搜索现在只对唯一匹配且偏差不超过 0.1 mil 的精确焊盘启用此步骤。验收仍按原始焊盘与实际铜线测量。

[回退实测](file:///E:/HomeProject/free-router/runs/feeds-20261213/recovery-h/recovery.json)使用旧落点同时重现了 GND 和 +3V3 的两条悬空线告警。工具保存失败证据，自动撤销可选动作，再跑整套检查。结果恢复到原始 1,140 段、198 孔，铜线文件 SHA-256 与同一输入的原始布线一致。若第二次检查仍失败，放弃当前候选。

## 复跑

在仓库根目录使用本机实验的 JDK、JAR、预处理器、叠层和基线。对照程序会核验双方的原始输入和实际铜线。输出地址应为新路径。

```powershell
$src='runs/vl822-joint-20261212/junctionverified-audit'
$earlier='runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar="$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep='D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA='D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS='-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$root="runs/return-check-$(Get-Date -Format 'yyyyMMdd-HHmmss')"
$fixture='runs/vl822-batch-20261212/input-lateral'
$z="$earlier/p4-3313-z.json"
$channels='runs/vl822-tool-limit-20261212/channels.json'
$out="$root/auto12"
$old='runs/access-20261212'
python -B -m free_router route-pairs --no-prefix-fit --no-transition-fit --no-layer-fit --work $fixture --reference-gap 12 --budget 120000 --placement-limit 2 --relief-limit 5 --backtracks 0 --layer-z $z --supply-array 4 --via-size 18 8 --check-clearance $jar $prep --out $out
if ($LASTEXITCODE -ne 0) { throw 'Six-layer routing failed' }
python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$root/checked-auto12.json" --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Six-layer review failed' }
python -B -m bench.trial_view --routed $out --review "$root/checked-auto12.json" --compare "$old/joint12" "$old/checked-joint12.json" --out "$root/layers-auto12.html"
if ($LASTEXITCODE -ne 0) { throw 'Six-layer view failed' }
python -B -m bench.compare_signal_trials --trial "$old/joint12" "$old/checked-joint12.json" --trial $out "$root/checked-auto12.json" --out "$root/compare-layers.json"
if ($LASTEXITCODE -ne 0) { throw 'Six-layer comparison failed' }
foreach ($k in @('h','rc')) {
    if ($k -eq 'h') {
        $work='bench/fixtures/h723'
        $options=@('--max-move-mm','44','--layouts','2','--passes','14','--timeout','110')
    } else {
        $work='bench/fixtures/rc4'
        $options=@('--max-move-mm','18','--layouts','3','--passes','20','--timeout','145')
    }
    $pipeline="$root/$k-pipeline"
    python -B -m free_router route-link --clock --auto-refine --work $work --router $jar --dsn-prep $prep --drill 12 --hole-gap 11.8 --attempts 2 @options --out $pipeline
    if ($LASTEXITCODE -ne 0) { throw 'Four-layer routing failed' }
    python -B -m bench.audit_pipeline --routed $pipeline --recheck $jar "$root/recheck-$k" --out "$root/review-$k.json" --view "$root/full-$k.html"
    if ($LASTEXITCODE -ne 0) { throw 'Four-layer review failed' }
    python -B -m bench.compare_feeds --before "runs/tree-neck-20261212/$k-pipeline/trees" --after "$pipeline/trees" --out "$root/compare-$k.json" --view "$root/compare-$k.html"
    if ($LASTEXITCODE -ne 0) { throw 'Four-layer comparison failed' }
}
```
