# 串联器件错位时的差分布线

55 × 55 mm 六层 VL822 上，三组串联电容同时错开约 38 mil 时，固定布局的搜索停在 DP14。开启自动调整后，`route-pairs` 根据连续出现的阻塞点，依次调整六颗电容并完成 104 网。整板共 1,336 段走线、191 个过孔。每颗电容最多移动 19 mil，低于默认的 24 mil 上限。

[直接查看移件前后的轮廓](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP19) · [三通道候选工程](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-triple/) · [搜索记录](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-triple/report.json) · [独立复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-triple.json)

## 三处阻塞如何解除

工具只从测试板上的焊盘、网络、规则和搜索结果决定如何移动。每次调整都从原始测试板重算累计位移。下表的错位是两侧焊盘分别投影到器件轴线后的绝对值。所有位置单位均为 mil。

| 首次受阻的差分对 | 器件位移 | 两端原错位 | 两端剩余错位 | 横向间距 |
| --- | --- | ---: | ---: | ---: |
| [DP14](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP14) | CTX7 沿 X −19，CTX8 沿 X +19 | 38 / 38 | 0 / 0 | 78.7 |
| [DP6](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP6) | CTX1 沿 Y +18.975，CTX2 沿 Y −18.975 | 38 / 37.9 | 0.05 / 0.05 | 78.8 |
| [DP19](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP19) | CTX10 沿 Y −19，CTX9 沿 Y +19 | 38 / 38 | 0 / 0 | 54 |

CTX1 与 CTX2 输入焊盘的中心距相差 0.1 mil。程序让两端平均分担残差，未修改封装。每组横向间距均与输入一致。查看器中的虚线框和实线框分别表示输入和输出的器件包围框。

搜索过程也出现与移件无关的阻挡，例如 DP5 的出口被 DP8 占用。通过推迟 DP8 重布即可解决。整板布通后，工具继续执行[联合拆线和回流优化](file:///E:/HomeProject/free-router/docs/pair-exchange.md)，联合改走 DP14 和 [DP17（SSRX0）](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#DP17)，共减少四个信号过孔。SSRX0 两腿各 35.29268 mm，含两次换层的 3.0068 mm 孔壁。工具将一个新生成的独立地孔移向新换层点，两处距离从 84.7、75.9 mil 降至 30.4、49.8 mil。

## 对照结果

| 输入与限制 | 布局调整结果 | 查看 | 证据 |
| --- | --- | --- | --- |
| 原板 | 无需移动，走线 SHA-256 与上版一致 | [原板 SSRX0](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/vl822.html#DP17) | [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-vl822.json) |
| CTX4 沿 X +19，关闭移件 | 可以直接布通 | [DP3](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-east.html#DP3) | [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-east.json) |
| CTX9 沿 Y −19 | 旧版三次同向移件均失败，新版一次重试，两颗各移 9.5 | [移件](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-stagger.html#placement) | [固定布局](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-inlet-fixed/report.json) · [旧版同向移动](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-inlet-rigid/report.json) · [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-stagger.json) |
| 同上，锁定 CTX10 | 只移动 CTX9，恢复原布局 | [移件](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-locked.html#placement) | [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-locked.json) |
| CTX9、CTX10 沿 Y −23、+15，CTX4 沿 X +19 | 只调整 CTX9、CTX10，各 19，CTX4 保持输入位置 | [移件](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-one.html#placement) | [固定失败](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-split-fixed/report.json) · [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/verified-one.json) |
| DP14、DP19 两组同时错开 | 一次重试卡在 DP19，两次重试通过 | [两组](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-dual.html#placement-DP14) | [一次重试](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-dual-single/report.json) · [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-dual.json) |
| DP14、DP6、DP19 三组同时错开 | 一次重试卡在 DP6，默认三次重试通过 | [三组](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/view-triple.html#placement-DP6) | [一次重试](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/route-triple-single/report.json) · [复核](file:///E:/HomeProject/free-router/runs/vl822-align-20261212/review-triple.json) |

上述七份通过复核的结果均接通 20 对差分、63 条其他非地网络及地网。Freerouting 原始导入、端点配准、铜体接触三种冻结检查均为 0 未连、0 违规。1 mil 和 2 mil 网格都能从所有受测地网接入点到达对应内层主区域。几何 SI 提示为 0。九处钻孔与贴片焊盘重叠来自按原约束重建的 U1.77 散热孔阵列。

19 对点对点差分线的换层均对称，计入孔壁的最大长度差为 0.001018 mm。五条串联通道也分别满足预算。镜像触点分支 DP20 单独计算，两组端点的差值分别为 0.21918 mm 和 0.89671 mm，限值为 1.27 mm。

## 搜索如何决策

1. [整板求解](file:///E:/HomeProject/free-router/free_router/route_pairs.py)先固定器件，根据实际挡路的铜线拆线并重排。布局已能通过时不调整器件。某个差分对在搜索中没有可行候选，且它属于串联通道时，再检查该通道的几何。
2. [串联器件对齐](file:///E:/HomeProject/free-router/free_router/series_alignment.py)沿两个焊盘的连线测量错位，同时核对两侧的网络关系。仅考虑同面、双焊盘、焊盘几何已知的 R/C 器件。两颗焊盘方向及节距要匹配，对齐不改变横向间距。单颗锁定时，另一颗可向它对齐。锁定或有预布铜保护的网络不参与调整。
3. 取每颗器件在位移半径内能到达的区间，先试两者最大位移最小的位置。若成对换层出口受阻，再在公共区间采样。弯折通道会先按线宽、间距和通孔规格试走，最多检查 1,200 个搜索状态。未搜到的方案排到后面，最终仍由整板布线及复核决定是否接受。
4. 前一个受阻线对已经找到可行路径，后续又有其他线对没有候选时，工具可以继续调整另一组器件。每次都从输入布局重建全部位移，重查移动件间的封装和焊盘间距，已参与的器件不得在同一方案里再次位移。失败可返回其他候选，布局间不复用已布铜线。不同布局共享 `--placement-limit`，默认为 3，每个布局内部的拆线和排序重试由 `--relief-limit` 控制。单颗 `--move-radius` 默认为 24 mil。
5. [独立复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新加载源板、空板和布线结果。逐项核对 DSN 与板文件的引脚位置、封装和锁定约束，按每一级的搜索记录确认前一组调整已提供路径，再从四个焊盘的实际坐标复算调整前后的纵向错位和横向间距。

## 适用范围

这些样本保留原有器件、板框、位置约束、平面与设计规则。测试输入删除 1,469 段线、196 个过孔及 DSN 布线，清空预布线中的 132 条线和 65 个孔提示。保留原设计的引脚出线宽度、连接器供电宽度、地网规则和散热孔数量。人为错开器件用于检验求解器，原板无需跟随这些移动。

试走和整板搜索都有预算限制，目前只支持这类器件沿焊盘方向平移。SI 指标和含孔壁的铜长来自几何计算，未进行实板电气测量。离线候选进入生产前仍要在编辑器重铺铜、做原生 DRC，并核对叠层、阻抗和过孔工艺。

## 复跑 55 mm 整板

进入仓库根目录运行下列 PowerShell。需要本机参考快照、六层叠层和同版冻结检查工具。只有生成测试板时才设置扰动，布线命令读取该测试板。串联通道由布线器推断，独立复核使用原始 TX 通道表。每次运行创建新目录。

```powershell
$case = 'runs/alignment-replay-' + (Get-Date -Format yyyyMMdd-HHmmss)
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$z = "$base/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$fixture = "$case/input"
$out = "$case/route"
python -B -m bench.withhold_pairs --work $src --out $fixture --strip-route-hints --all-routable --preserve-pin-widths --preserve-connector-widths --preserve-ground-rules --shift-components 0 -23 CTX9 --shift-components 0 15 CTX10 --shift-components 19 0 CTX7 --shift-components -19 0 CTX8 --shift-components 0 -19 CTX1 --shift-components 0 19 CTX2
if ($LASTEXITCODE -ne 0) { throw 'Fixture generation failed' }
python -B -m free_router route-pairs --work $fixture --reference-gap 9.35 --budget 120000 --relief-limit 5 --backtracks 0 --layer-z $z --check-clearance $jar $prep --supply-array 4 --via-size 18 8 --no-balance-returns --out $out
if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
python -B -m bench.audit_pair_trial --source $src --fixture $fixture --routed $out --physical "$out/physical" --layer-z $z --channels $channels --out "$case/review.json" --plane-cells 2 1
if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
python -B -m bench.trial_view --routed $out --review "$case/review.json" --out "$case/view.html"
if ($LASTEXITCODE -ne 0) { throw 'View failed' }
```

无需 VL822 数据即可运行 `python -B -m unittest discover -s tests -p test_series_alignment.py`。另有三组互不相连的测试通道，每组都有顶层禁布区。只允许两个布局时，工具拒绝导出部分结果。允许三个布局后，六颗器件各调整一次，六个线对全部接通。测试还覆盖锚点、受保护的网络、误移其他器件、间距不足、旋转或焊盘数据不完整、篡改搜索记录等情形。
