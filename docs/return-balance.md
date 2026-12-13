# 整板回流孔联合调整

本文单独测量固定信号线时的地孔重排。当前默认流程还会尝试[差分线避让和成对移孔](file:///E:/HomeProject/free-router/docs/return-corridor.md)。复跑本页数据时使用 `--no-return-corridors`。

在 55 × 55 mm 六层 VL822 原布局上，22 个受检换层点中有 20 个离最近的参考地孔或接地通孔焊盘更近，两个保持不变。最远距离由 88.0 mil 降至 69.1 mil，平均值由 49.76 mil 降至 37.56 mil。器件、走线、信号孔和供电孔均保持原样。总孔数仍为 191。

[交互查看原板的 22 个换层点](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#returns) · [SSRX0](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#DP17) · [本轮候选](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/route-vl822/) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/review-vl822.json)

在下拉框中选一个换层点，视图会定位到该点。切换「优化前」「优化后」时保持视角。虚线显示换层点到相应版本最近回流点的直线距离。板图只绘制走线、焊盘和孔。

## 三种整板布局

各次均从空线、空孔启动，使用相同的叠层和规则。每行都与本行对应的完整布通结果对比。三种布局均接通 104 网，三种冻结导入检查各为零未连、零违规。内层地平面在 1 mil 和 2 mil 两个网格下的所有受检接入点均可达。

| 输入布局 | 重新布置的地孔 / 总过孔 | 回流距离缩短 | 平均值变化，mil | 复核 |
| --- | ---: | ---: | ---: | --- |
| [原板](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#returns) | 12 / 191 | 20 / 22 | 49.76 → 37.56 | [基准](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-vl822.json) · [新结果](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/review-vl822.json) |
| [三组串联电容错位](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-triple.html#returns) | 12 / 191 | 20 / 22 | 49.99 → 37.75 | [基准](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-triple.json) · [新结果](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/review-triple.json) |
| [上行口两颗电容沿 Y 偏移 −24 mil](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-tight.html#returns) | 10 / 190 | 18 / 22 | 52.17 → 38.98 | [基准](file:///E:/HomeProject/free-router/runs/vl822-portfolio-20261212/review-refit-tight.json) · [新结果](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/review-tight.json) |

每组的最远距离都由 88.0 mil 降至 69.1 mil，未发现受检点变远。19 对点对点差分线换层对称，最大含孔壁长度差 0.001018 mm。带两组端点的 DP20 单独复核，最大差为 0.89671 mm，限值 1.27 mm。五条串联通道和 1,137 条其他端点路径的读回结果与各自基准完全相同。

原板的 [HSD1](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#DP8) 最远回流距离由 88.0 降至 45.6 mil，SSRX0 四处分别从 27.0、30.4、49.9、49.8 降至 26.7、30.1、40.5、49.6 mil。当前最长的一处是 [DP19](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/view-vl822.html#DP19) 的 `$1N5458`。原板重新求解两次，输出走线文件的 SHA-256 相同，见[第二次复核](file:///E:/HomeProject/free-router/runs/vl822-returns-20261212/review-check.json)。

## 策略及限制

1. [整板调度](file:///E:/HomeProject/free-router/free_router/route_pairs.py)在空线、空孔输入重建了地网后自动启用该步骤。已有布线的板、锁定网络、有预布铜保护的地网不会参与。只有此次求解生成且有唯一归属的独立缝合孔才可重新分配。连接焊盘、走线和散热阵列的孔保持原位。
2. [位置搜索](file:///E:/HomeProject/free-router/free_router/return_balance.py)按实际过孔外径、钻孔和净距生成环形采样点，再沿相邻信号孔连线的垂直平分线搜索。候选点须满足板边、禁布区、异网净距、同网隔离和整个焊环的平面覆盖约束。固定接地孔和通孔焊盘参与最近距离计算。
3. 按从远至近的距离列表依次优化，首先缩短最远一项。每个候选都与初始布局逐点比较，禁止以牺牲其他受检点换取最远值改善。必要时同步换两个相互挡位的孔。再用 2、0.5、0.125 mil 的步长做局部细化。总孔数和孔规格不变。允许把已失去原用途的独立孔分配给另一对信号，原板最大的位置变化约 17.55 mm。
4. 该步骤使用有界搜索。每个地网最多处理 48 个可动孔和 96 个受检换层点，要求可动孔规格一致，所有地网合计最多检查 16,000 个新位置，且受 `--budget` 限制。超出范围或无法确认改善时保留进入该步骤前的候选。当前实现只处理已有回流覆盖、共用同一地网参考的换层点。
5. [独立复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)按索引和走线记录还原所有改动，校验还原后走线文件的 SHA-256，从孔和接地通孔焊盘的实际坐标逐项重算距离。若[导出检查](file:///E:/HomeProject/free-router/free_router/pair_job.py)出现确认的违规，会先重验重新分配地孔之前的候选，必要时再重验联合拆线之前的版本。检查过程出错或证据被改写时停止导出。
6. 几何距离只衡量换层点与参考地接入点的邻近程度。尚未实测回流阻抗、眼图和辐射。仍需在编辑器内重铺铜、做原生 DRC，并确认 U1.77 的九个散热孔工艺。跨区域调整需要额外留意未纳入几何检查的屏蔽与地孔栅栏要求。

## 复跑原板

从仓库根目录运行。其余两组可将输入替换为[错位样本](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/input-triple/)或[整体偏移样本](file:///E:/HomeProject/free-router/runs/vl822-ground-20261212/input-tight/)。复跑需要下列本地基准和检查工具。

```powershell
$case = 'runs/return-replay-' + (Get-Date -Format yyyyMMdd-HHmmss)
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$fixture = 'runs/vl822-ground-20261212/input-104'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$z = "$base/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
foreach ($stage in @('before','after')) {
    $flags = @('--no-return-corridors')
    if ($stage -eq 'before') { $flags = @('--no-balance-returns') }
    $out = "$case/route-$stage"
    python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 @flags --out $out
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review-$stage.json" --plane-cells 2 1
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
python -B -m bench.trial_view --routed "$case/route-after" --review "$case/review-after.json" --compare "$case/route-before" "$case/review-before.json" --out "$case/returns.html"
if ($LASTEXITCODE -ne 0) { throw 'View failed' }
```
