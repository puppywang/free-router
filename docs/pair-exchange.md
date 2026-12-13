# 从完整布通到联合缩短差分线

55 × 55 mm 六层 VL822 在原布局和两组扰动布局上均从零走线、零过孔接通 104 网。相对[关闭联合优化的空板基准](file:///E:/HomeProject/free-router/docs/ground-routing.md)，每套都少 4 个信号过孔。新一轮只重排 DP14、DP17（SSRX0）以及工具刚生成的一个独立地孔。每套 1,137 条普通信号和供电端点路径的读回结果与对应基准完全一致。器件坐标、BOM 和板框保持各自的输入值。

| 布局 | 线段 | 过孔 | SSRX0 最远回流距离 | 对比与证据 |
| --- | ---: | ---: | ---: | --- |
| 原布局 | 1,337 | 195 → 191 | 49.9 mil | [对比](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit.html#DP14) · [完整候选](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/route-refit/) · [复核](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-refit.json) |
| CTX9、CTX10 沿 Y 偏移 −12 mil | 1,336 | 195 → 191 | 52.2 mil | [对比](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit-shift.html#DP17) · [复核](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-refit-shift.json) |
| CTX9、CTX10 沿 Y 偏移 −24 mil | 1,336 | 194 → 190 | 59.0 mil | [对比](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit-tight.html#DP17) · [复核](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-refit-tight.json) |

[交互查看 SSRX0](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/refit.html#DP17)时，切换「优化前」「优化后」可在同一视角核对两组信号孔和绿色圆圈标出的地孔。图上的优化前是完整空板基准。检查面板随选定版本切换，几何来自相应文件，内层参考平面没有绘出。

## 结果如何比较

* DP14 的两腿在基准中分别长 29.40567、29.37946 mm，每腿含两段共 3.0068 mm 的孔壁。现在均为 26.04869 mm，全部在 Top，合计缩短 6.68775 mm。最初保存的参照板在此处分别长 26.02447、26.01006 mm。后者仅用于事后对照，没有把这两根线提供给搜索器。
* SSRX0 保留每腿 2 个对称换层孔和 35.29268 mm 长度。19 对点对点差分的最大对内长度差从 0.02621 降至 0.001018 mm。5 条经过串联器件的完整通道最大差为 0.001018 mm。分支 DP20 单列，表贴端差 0.21918 mm，通孔端差 0.89671 mm，项目限值为 1.27 mm。所有长度均为按层叠计入孔壁的几何长度。
* 只执行差分重排时，原布局 SSRX0 发生位移的两个换层点距最近回流孔为 83.7、75.9 mil。工具将同一批生成的一个地孔移到新位置后，两处距离为 30.4、49.8 mil。原布局另外两处仍为 27.0、49.9 mil。整板 22 处回流检查中最远为 88 mil，无缺失，项目限值为 100 mil。距离按模型中的最近同参考网通孔中心计算，包含接地通孔焊盘。
* 三套板逐一比对了三个阶段。对照一是[空板基准](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/review-array.json)。对照二是[仅重排差分对](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-final.json)，与[已布通板单独运行](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-retrofit.json)得到的走线和过孔几何一致。第三阶段是[最终整板复核](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-refit.json)，相对第二阶段仅一个 GND 过孔变更位置。相对于最初保存板，原布局 19 对中单腿最大增量为 0.514 mm。
* 原始、端点配准、铜体接触三种冻结导入分别报零违规、零未连。三种模式在每套板上产生的 DSN 摘要相同，可视作一次物理检查。另从输出重建铜连通图，重测孔间距、差分路径、回流与地网。每套板的 1 mil 和 2 mil 网格均显示地网连通。最小孔壁间距 16.2 mil，规则值 11.8 mil。差分走线到无关非地过孔的最小边缘距离 9.399 mil，设置值 9.35 mil。

## 工具如何决策

1. [联合拆线](file:///E:/HomeProject/free-router/free_router/pair_exchange.py)先找两个端点位于同层、两腿均有往返换层的点对点差分对。将其他层的线段投回端点层，用线宽和净距识别阻挡物。每组最多同时释放两个阻挡对。锁定网、预布网和分支不参与。选择过程只依赖几何和规则，无须指定 DP14、SSRX0、板号或坐标。
2. [成对搜索](file:///E:/HomeProject/free-router/free_router/route_pairs.py)按线宽和净距得到多个搜索步长，两腿一起走。按长度和偏差排序后，逐个尝试接回阻挡对。主对必须消除换层且两腿均缩短，阻挡对不得加长或增加换层，耦合、对内偏差和串联通道偏差均需通过复查。首选路径堵住同组网络时，预留的搜索预算用于重试。组外铜线固定。
3. [回流调整](file:///E:/HomeProject/free-router/free_router/return_refit.py)只在本次任务重建的地网上，找原来服务于移动换层点的独立回流孔。固定焊盘、引线孔、散热孔和已有地孔不动。在两处换层点邻域搜索并细化落点，要求各参考层保留完整焊环、间距合规、所有已有回流距离不增加，目标两处的最远距离必须缩短。读回时[逆向还原](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)每一次地孔位移，复算并核对改进值。
4. [验收与回退](file:///E:/HomeProject/free-router/free_router/pair_job.py)保留首次布通的结果。优化失败则保留原解。优化后的方案出现明确的冻结违规时，原解在独立目录再次验收。若检查程序故障、输入变更或报告哈希不符，停止导出。接受的铜线在输出目录根部，失败试验只供诊断。

查看[搜索记录](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/route-refit/report.json)中的 `pair_exchanges`、`return_adjustments`、`drill_check` 和 `clearance_review`。重建整个地网且初始走线和过孔均为空时，`route-pairs` 默认在布通后尝试一组，`--pair-exchanges 0` 关闭此步骤。其他情况默认关闭。显式设置 `--pair-exchanges N` 可尝试 1 至 8 组。已布通板只允许修改选中的差分对，已有地孔保持不动。与 `--shorten` 分次运行。

## 本机复现

从仓库根目录运行。输入及工具路径与[空板基准](file:///E:/HomeProject/free-router/docs/ground-routing.md)一致。`--channels` 只在独立复核时提供，布线器自行识别串联通道。

```powershell
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$blank = 'runs/vl822-ground-20261212'
$case = 'runs/exchange-replay-' + (Get-Date -Format yyyyMMdd-HHmmss)
foreach ($key in @('104', 'shift', 'tight')) {
    $suffix = if ($key -eq '104') { '' } else { "-$key" }
    $inputBoard = "$blank/input-$key"
    $out = "$case/route-$key"
    $review = "$case/review-$key.json"
    python -B -m free_router route-pairs --work $inputBoard --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 --no-balance-returns --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $inputBoard --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out $review --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
    python -B -m bench.trial_view --routed $out --review $review --compare "$blank/route-array$suffix" "$blank/review-array$suffix.json" --out "$case/view-$key.html"
    if ($LASTEXITCODE -ne 0) { throw 'Comparison failed' }
}
```

已布通的工程可将 `--work` 直接指向 `"$blank/route-array"`，加上 `--pair-exchanges 1`，换用新输出目录。复核时 `--source` 指向该已布通输入，省略 `--fixture`。

## 验证边界

上述三种布局属于同一电路，保留了元件布局、设计规则和内层平面边界及开窗。此处未移动器件。已有[器件微调试验](file:///E:/HomeProject/free-router/docs/layout-relief.md)单独覆盖需要让出通道的情况。尚需在其他真实多层高速板上做同等规模的空板验证。交付物为本地布线候选，立创 EDA 云端工程未修改。原生重铺铜和 DRC、制板工艺、阻抗及实测信号质量仍待验证。
