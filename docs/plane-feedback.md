# VL822 · 从实际铺铜反推换层间距

**55 × 55 mm 的 104 个网络已从空铜布通。所有过孔均用 18/8 mil，整线宽检查通过。** 本页的新增结果均为离线评估，线上 PCB2_2 保留上次立创重铺铜和保存后 DRC 为零的版本。

[线上原布局最终复核](file:///E:/HomeProject/free-router/runs/feedback-20261214/return80.html) · [标准测试布局](file:///E:/HomeProject/free-router/runs/feedback-20261214/main.html) · [原始布线报告](file:///E:/HomeProject/free-router/runs/feedback-20261214/routed/report.json) · [独立复算](file:///E:/HomeProject/free-router/runs/feedback-20261214/routed-review.json) · [线上保存记录](file:///E:/HomeProject/free-router/docs/editor-planes.md)

> 2026-12-16 后续：“约 2.6 µm 最小余量”拆开测量后，差分线到无关过孔避空的最小余量为 3.472 mil。0.101 mil 只出现在本对伴线孔处，是孔距下限的构造值。真正偏薄的是地孔焊环，已用 [`fit-ground`](ground-fit.md) 从 0.103 mil 放宽到 1.692 mil，最远回流从 79.3 mil 降到 73.9 mil。

在页面的“地平面避空估算”中选择最小余量，视图会定位到对应过孔。橙圈表示按源文档实测间距重建的非地过孔避空。圆圈内隐藏的地铜、焊盘开窗和边界形状需要由立创重铺铜确认。

## 构造与复核

- [测量与绑定](file:///E:/HomeProject/free-router/free_router/plane_feedback.py)从立创源文档读取两层 GND 实心铺铜和过孔。核对器件 ID、引脚与网络的对应关系、孔径和每层开窗圆弧，再取两层中最大的实测值。当前限定单一地网、同规格通孔和能明确识别的实心铺铜。原始孔位只用于提取间距和校验源文档，布线工作目录只继承标量参数、文档标识和哈希。
- [候选间距](file:///E:/HomeProject/free-router/free_router/spacing.py)在放置线或孔时双向检查。实测避空从非地孔焊盘外缘向外 9.1 mil，构造时另留 0.1 mil。两个直径 18 mil 的地孔和非地孔中心距至少 27.2 mil。5.45 mil 差分线在整线宽模式下，中心到伴线孔中心至少 20.925 mil。无关非地网络仍使用 12.5 mil 的八边形线边净距。排除本网络自身的过孔。
- [跨层通道](file:///E:/HomeProject/free-router/free_router/paired_channel.py)把增加的孔距分配到原通道中心两侧，给相邻的控制网络留出走线空间。[反序接口](file:///E:/HomeProject/free-router/free_router/branch_route.py)同时根据 45° 短支路的垂直投影决定两孔间距。地孔换位回退后可以先试先前成功的孔位组合，重新算线、核对回流并扣除剩余预算。
- [独立审核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新测量带哈希的源文档，复核导出约束和铜线，按 DSN 层高计入孔壁长度。[对照程序](file:///E:/HomeProject/free-router/bench/compare_plane_feedback.py)用独立的点到有限线段投影计算中心线和线边余量，再以 2.5、2、1 和 0.5 mil 网格复核 SI。线边相交数按线段与过孔组合计数，拆分走线会改变计数。

## 线上器件原位重布

优先复核 [return80 交互图](file:///E:/HomeProject/free-router/runs/feedback-20261214/return80.html)。[同布局复算](file:///E:/HomeProject/free-router/runs/feedback-20261214/verified.json)对照了线上读回、上轮同布局铜线和本轮候选。三者的外框相同。候选与线上 129 个器件原点、面别、角度一致，按位号、脚号、网络和坐标核对的 DSN 触点为 428/428。元件表中 CTX1、CTX8、RL2 合计四个焊盘的显示坐标相差 0.1 mil，核对时使用布线所用的 DSN 坐标。

| 指标 | 上次线上读回 | 原位空铜重布 | 再补一个地孔 |
|---|---:|---:|---:|
| 已布通网络 | 104 | 104 | 104 |
| 线段 | 1281 | 1338 | 1338 |
| 过孔，均为 18/8 mil | 192 | 194 | 195 |
| 地孔焊环进入避空 | 12 | 0 | 0 |
| 差分中心线进入避空 | 13 | 0 | 0 |
| 差分线边缘进入避空 | 27 | 0 | 0 |
| 最小地孔余量，mil | −3.048 | +0.103 | +0.103 |
| 最小差分线边缘余量，mil | −2.900 | +0.101 | +0.101 |
| 最远回流，mil | 61.3 | 93.1 | 79.3 |
| 走线总长，mm | 1955.70 | 1953.83 | 1953.83 |

[空铜布线报告](file:///E:/HomeProject/free-router/runs/feedback-20261214/fixed/report.json)记录了四个相邻端口信号的联合出孔过程。步距取线宽的 0.5 倍时，四组候选各有 24 至 31 个位置，无法组成合法的四孔组合。[出孔搜索](file:///E:/HomeProject/free-router/free_router/signal_maze.py)在小组初次失败后以 0.55、0.65 倍步距分组重试，共用原信号预算。这次在 0.55 倍步距下找到可行解，全程没有移动元件。0.65 倍优先的对照实验也布通了，见[备用方案](file:///E:/HomeProject/free-router/runs/feedback-20261214/offset.html)。

[独立复核](file:///E:/HomeProject/free-router/runs/feedback-20261214/fixed-review.json)中 20 对差分共 21 组端点均匹配换层，19 对点到点和 5 条串联 TX 的最大差均为 0.10226 mm。DP20 分支最大差 0.91539 mm，低于 1.27 mm。中段非耦合总长 0.21519 mm。原 U1.77 的 9 个散热孔保留。

[回流优化](file:///E:/HomeProject/free-router/free_router/reinforce_returns.py)先找可覆盖超出目标距离的换层点的地孔，再逐个验证能否单独覆盖。此次取 80 mil 为优化目标，原验收限值仍为 100 mil。找到两个候选位置，选用一个地孔后，HSD1+、HSD1− 在该处从 93.1、89.7 mil 缩短到 28.4、44.9 mil。26 处回流距离相对空铜重布版均未增加。四档网格无 SI 告警，1 和 2 mil 平面模型均连通。追加地孔后检查已有走线与孔位完全保留，并重新运行[三种冻结 DRC](file:///E:/HomeProject/free-router/runs/feedback-20261214/return80/physical/report.json)，均为零未连、零违规。

[最终离线铜线](file:///E:/HomeProject/free-router/runs/feedback-20261214/return80/tracks.json)的 SHA-256 为 `95825ca6cf5169b05ee0c4777c6799b4f989ba2205ef8bfb2cac903dbd85fb63`。[优化与重放记录](file:///E:/HomeProject/free-router/runs/feedback-20261214/return80/report.json)包含原始输入、铜线和冻结检查的哈希。立创原生重铺铜和 DRC 待完成。最小余量约 2.6 µm，仅代表模型中的几何余量。模拟坐标按 mil 取整后，保留四位和三位小数的线边最小余量分别为 0.10098、0.10065 mil，均满足 0.1 mil 预留。保留两位时降到 0.09122 mil，低于预留目标。导入时保留源坐标精度，并用重铺铜后的真实轮廓复核。

## 固定布局实验

[同布局对照](file:///E:/HomeProject/free-router/runs/feedback-20261214/routed-comparison.json)的输入为 129 个器件、104 个未连接网络、0 段走线、0 个过孔。保留电源线宽与地孔数量要求，移除 DSN 原走线和预布线提示。旧版、新版使用同一器件布局。这个固定测试布局的 CV14 比线上元件位置向右 24 mil，其他 128 个元件位置相同。

| 指标 | 旧版空铜结果 | 新版整线宽 | 上次线上读回 |
|---|---:|---:|---:|
| 未布通网络 | 0 | 0 | 0 |
| 过孔数，全部 18/8 mil | 191 | 195 | 192 |
| 地孔焊环进入避空 | 7 | 0 | 12 |
| 差分中心线进入避空 | 13 | 0 | 13 |
| 差分线边缘进入避空 | 20 | 0 | 27 |
| 最小地孔余量，mil | −3.047 | +0.103 | −3.048 |
| 最小差分线边缘余量，mil | −2.900 | +0.101 | −2.900 |
| 最远回流，mil | 63.8 | 76.2 | 61.3 |
| 估算走线总长，mm | 1956.9 | 1957.6 | 1955.7 |

表中的避空取实测 9.1 mil。若计入搜索预留的 0.1 mil，旧版空铜结果多一个临界地孔，新版依然为零。线上实际轮廓中每层有 12 个地孔外缘部分缺铜，钻孔处均保持接触。新布线的正余量仅是按孔间几何估算，换算约 2.6 µm，避免把它当作工厂公差。

[三份冻结检查](file:///E:/HomeProject/free-router/runs/feedback-20261214/routed/physical/report.json)的原始导入、端点配准、铜体接触均为零未连、零违规。20 对差分的 21 组端点均匹配换层。19 对点到点最大差 0.10226 mm，5 条串联 TX 最大差 0.10226 mm。DP20 两分支分别为 0.21918、0.91539 mm，分支上限 1.27 mm。编辑器总平面差 0.22098 mm，上限 0.254 mm。中段非耦合总长 0.21519 mm，分布在 DP17、DP19 和 DP12。26 处回流检查均有路径，最远 76.2 mil，限值 100 mil。四档网格均无 SI 告警。地平面在 2 和 1 mil 网格下全部接入。U1.77 的 9 个散热孔保持原约束。

正式命令与开发期间独立运行的铜线文件逐字节一致。SHA-256 为 `d00dfbe0403da5cc2c74834cef7b56493f8fa4bfdd39c0447e01d8ed62736c7b`。模拟将坐标取至小数点后四位，地孔和线边余量仍分别约 0.1032 和 0.1010 mil。立创可能合并、拆分走线，仍需用真实回读确认结果。此前源文档的物理层厚记录与六个 DSN 铜层尚未逐项对应，阻抗和眼图尚未验证。

## 复现与边界

在项目根目录打开 PowerShell，下面示例使用项目现有的 Java、DSN 预处理器和归档输入。每个结果目录须使用新名称。未提供源文档时，已有工作目录会沿用自身的校准参数。若仅传 `--plane-source`，验收按差分中心线检查。整线宽验收还需要 `--plane-full-width`。两种模式都要求地孔焊环与异网过孔避空之间保留余量。

```powershell
$ErrorActionPreference='Stop'
$root = "runs/feedback-recheck-$(Get-Date -Format yyyyMMdd-HHmmss)"
$fixture = 'runs/vl822-batch-20261212/input-lateral'
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$z = "$earlier/p4-3313-z.json"
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'

$live = 'runs/live-20261214'
$control = 'runs/exchange-20261213/fresh/routed'
$common = @('--layer-z', $z, '--plane-source', "$live/saved.source", '--plane-full-width',
            '--reference-gap', '12.5', '--octagonal-reference', '--via-size', '18', '8',
            '--check-clearance', $jar, $prep, '--budget', '120000', '--supply-array', '4',
            '--placement-limit', '0', '--relief-limit', '5', '--backtracks', '0')

function Invoke-CalibratedTrial($inputDir, $outName, $baseline) {
    $trial = "$root/$outName"
    $audit = "$trial-review.json"
    python -B -m free_router route-pairs --work $inputDir @common --out $trial
    if ($LASTEXITCODE -ne 0) { throw "Route failed" }
    python -B -m bench.audit_pair_trial --source $source --fixture $inputDir --routed $trial `
        --physical "$trial/physical" --layer-z $z --channels $channels --plane-cells 2 1 --out $audit
    if ($LASTEXITCODE -ne 0) { throw "Copper audit failed" }
    python -B -m bench.compare_plane_feedback --routed $trial --review $audit --control $baseline `
        --live "$live/saved" --out "$trial-comparison.json"
    if ($LASTEXITCODE -ne 0) { throw "Clearance comparison failed" }
    python -B -m bench.trial_view --routed $trial --review $audit --out "$trial.html"
    if ($LASTEXITCODE -ne 0) { throw "View generation failed" }
}
Invoke-CalibratedTrial $fixture "routed" $control
```

复核线上相同器件位置时，继续运行下列命令。CTX9、CTX10、CV14 的偏移量以早期母版为原点。生成空铜测试输入时执行偏移，选路阶段固定全部器件。

```powershell
$aligned = "$root/saved-placement"
python -B -m bench.withhold_pairs --work $source --all-routable --strip-route-hints `
    --preserve-ground-rules --preserve-connector-widths --preserve-pin-widths `
    --shift-components 22 0 CTX9 CTX10 --shift-components -24 0 CV14 --out $aligned
if ($LASTEXITCODE -ne 0) { throw "Fixture failed" }
Invoke-CalibratedTrial $aligned "fixed" 'runs/pareto-20261214/auto/guard'
$settings = @('--work', "$root/fixed", '--layer-z', $z, '--channels', $channels,
              '--reference-gap', '12.5', '--target-mil', '80',
              '--check-clearance', $jar, $prep, '--out', "$root/return80")
python -B -m free_router reinforce-returns @settings
if ($LASTEXITCODE -ne 0) { throw "Return fitting failed" }
python -B -m free_router reinforce-returns @settings --verify
if ($LASTEXITCODE -ne 0) { throw "Return replay failed" }
python -B -m bench.compare_plane_feedback --routed "$root/fixed" --review "$root/fixed-review.json" `
    --control runs/pareto-20261214/auto/guard --live "$live/saved" --reinforced "$root/return80" `
    --view "$root/return80.html" --out "$root/verified.json"
if ($LASTEXITCODE -ne 0) { throw "Final comparison failed" }
```
