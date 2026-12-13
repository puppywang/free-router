# 从缺线板自动布通差分对和普通信号

`free-router route-pairs` 接受部分布线快照。工具根据铜连通图识别缺线，可单独补布普通信号、点对点差分对，也可同时处理两者。输入不需要目标走线、历史 SES、器件位号清单或人工指定通道。整批验收通过才输出 `tracks.json`。它离线工作，原始快照和编辑器保持原样。

对使用地参考的差分对，带上 `--reference-gap 12 --adaptive-reference` 可让工具自动检查线孔八边形间距，优先[局部联合调整](file:///E:/HomeProject/free-router/docs/joint-reference-fit.md)。新版会[按网络阻挡关系分组与比较整板走线](file:///E:/HomeProject/free-router/docs/regional-reference-fit.md)。必要时从原始输入严格重布，首轮普通信号受阻时最多再做一轮恢复或择优。12 mil 是 VL822 试验值。其他板应按实际叠层与设计规则设置间距。见[自动切换间距检查方式](file:///E:/HomeProject/free-router/docs/reference-envelope.md)和[多次换层的累计差优化](file:///E:/HomeProject/free-router/docs/prefix-fit.md)。

自动识别串联通道和器件移动范围见[布局与布线协同优化](file:///E:/HomeProject/free-router/docs/layout-relief.md)。下文记录早期固定布局试验，复现时可用 `--placement-limit 0` 固定所有器件。

## 一次补布 57 条网络

从 55 × 55 mm 的 VL822 六层板同时去掉 12 对差分线和 33 条普通信号，共 525 段线、34 个过孔。9 条普通信号各有 3 个焊盘，铜图共报告 66 个待连接的焊盘组。原有器件位置、地层、电源、部分已布信号和固定布线保留。工具根据冲突又拆掉并重布了已连通的 DP14。

| 检查项 | [保存版](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit) | [混合布线结果](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/route-final/report.json) |
| --- | ---: | ---: |
| 整板线段 / 过孔 | 1469 / 196 | 1370 / 190 |
| 33 条普通信号的平面走线总长 | 282.99 mm | 260.96 mm |
| 普通信号过孔 | 26 | 22 |
| 整板差分线未耦合中段合计 | 4.4 mm | 0.7 mm |
| 需要回流检查的换层点 / 缺回流 | 25 / 0 | 23 / 0 |

独立重读[输出铜线](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/route-final/tracks.json)，未连网络和悬空铜岛均为 0。13 对本次布过的线全部对称换层，未耦合中段合计 0 mm，计入孔壁后最大对内差 0.02356 mm。SSRX0 每根线长约 36.8895 mm，各有两枚信号孔。SSRX1 每根线从两次换层减到一次。5 条完整 TX 链最大差约 0.00102 mm。新线和新孔涉及的 35,915 个差分走线与异网非地孔组合，最小边缘间距为 9.492 mil。两次独立执行导出的铜线 SHA-256 一致。

与去线前的保存版做事后比较，普通信号 51 条端点路径里 38 条缩短、13 条增长。增量最大的是 USBOC4 的 RUP5.1 到 PSW4.3，含孔壁长度从 20.43 mm 增至 23.76 mm。这里没有向求解器提供已删除的路径。对输入中仍连通的普通支路，会按原始路径检查增长和孔壁长度。完整数据见[验收记录](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/verification.json)。

### 独立复核发现并修复的禁布区问题

第一次铜图全通后，[冻结导入](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/physical-57a/raw/physical.json)在 IN_CC2 检出两处禁布区间距违规。DSN 中两处机械禁布区分别覆盖 6 层，原先导入时漏掉了这 12 个图形。现在按与焊盘相同的坐标偏移导入板级禁布区，按层区分导线、过孔和两者均禁止的区域。遇到不支持的板级禁布区几何时，间距索引会报错。

[最终冻结导入](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/physical-final/report.json)三种模式的线距和孔距违规均为 0。原始导入仍有 5 组未连、35 条线端和 5 个过孔悬空提示。登记铜内接触后剩 3 组平面网络提示及 22 条线端提示，与保存版同口径结果一致。HSD0 的既有分支换层告警仍保留。本轮没有改动立创 EDA 在线工程，也没有对候选执行编辑器重铺、原生 DRC 或硬件测试。

### 普通信号的求解与回退

- [普通信号寻路](file:///E:/HomeProject/free-router/free_router/signal_maze.py)先对同一器件上必须换层的相邻引脚搜索多个出线孔位。每选一个候选就剔除其余引脚的冲突选项，遇到死路回退。这块板上的四个相邻引脚各有 46 至 54 个候选，经过 108 次选择、2,346 次组合检查后分配了四个孔位。
- 随后用八方向 A* 连接焊盘和已有支路。允许接入线段端点、明确切分的中点和同网通孔。若一条线被之前的走线堵住，按冲突记录撤销受影响的后续走线，调整顺序重试。普通网未能全部接通时，整组差分结果也不导出。
- 全部布通后，工具在其余走线固定的条件下，尝试不同的分支起点和计入实际层高的换层代价。普通分支重试不会增加过孔数或平面总长。对新布的普通信号再次检查所有焊盘间路径、同网孔盘接触及合并后间距。
- `--signal-retries` 默认允许每个差分方案重排普通信号 3 次。`--via-limit` 限制每根差分线或每条新增普通支路的通孔数。`--no-controls` 冻结普通信号，输入有普通飞线时将列出未处理的网络。普通信号重布排除电源、关键网、已声明的差分信号、预布线和锁定网络。

## VL822 六层板实测

测试基于 [PCB2_2 的 55 mm 保存版](file:///E:/HomeProject/free-router/docs/vl822-hub-mini-50mm.md)。单独的[样本生成脚本](file:///E:/HomeProject/free-router/bench/withhold_pairs.py)去掉 12 对信号的 311 段线和 8 个信号孔。板上其余铜线、器件位置、层叠和设计规则保留。样本清单仅供复核，寻路器从板上自动识别 24 条开路网络。该测试衡量现有布局上的补布和重布能力，尚未覆盖整板空白铜层起布。

| 检查 | [初始快照](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/input-12/withheld.json) | [常规搜索](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/route-final/report.json) |
| --- | ---: | ---: |
| 铜连通图中未连网络 | 24 | 0 |
| 本次要布通的差分对 | 12 | 12 对全部完成 |
| 额外释放的已连差分对 | 0 | 1 对 |
| 13 对中最大的含孔壁长度差 | 无完整路径 | 0.02356 mm |
| 13 对中未耦合中段合计 | 无完整路径 | 0 mm |
| 跨电容的完整 TX 通道 | 无完整路径 | 5 条通过 |
| 整板过孔 | 188 | 196 |

第一轮在 DP15（SSRX4）找不到出口。DP14 的两根线共触发 126 次搜索冲突。第二轮从同一份输入重新规划，先将 DP14 加入共同重布范围。DP14 的正线由 26.0245 mm 缩短到 25.8294 mm，负线也缩短，两根线的换层次数均为 0。原先仍布通的 DP14 按原路径独立检查增长上限。缺线对没有可用旧长度，工具不能根据测试前的走线筛选答案。

SSRX1 的搜索自动将一个无引线的独立地孔平移 16 mil，约 0.406 mm。正线从初次试算的 28.29 mm 缩短到 27.25 mm。与去线前的保存版事后比较，重布的 26 根线中最大增长约 1.46%。回流检查通过 25 处，其余网络的 17 处回流距离保持不变。

[常规结果的 Freerouting 冻结导入](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/physical-final/report.json)线距和孔距违规均为 0。原始导入报告 5 组未连、43 条线端及 5 个过孔悬空提示。登记同网铜内接触后还剩 3 组未连和 22 条线端提示，与保存版相同。HSD0 的一个换层位置告警仍保留。以上均为本地验证，本轮未在立创 EDA 保存或重铺试验候选。

## 加入地层避空后的同一批任务

保存版 L2、L5 实际重铺后，异网过孔避空边缘距孔环外缘最远约 9.10 mil。此次试验增加 0.25 mil 余量，设置 `--reference-gap 9.35`。搜索先给反序连接器预留成对换层的位置，再布通相邻通道。每对每轮最多检查 80,000 个几何候选，关闭同一顺序内的路径回退，仍允许根据冲突释放相邻差分对。

**[加严后的候选](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/route-wide/report.json)同样清除了 24 条飞线。** 13 对的未耦合中段合计 0 mm，最大对内差 0.02356 mm，5 条 TX 通道的最大差约 0.00102 mm。按序列化铜线重新计算，涉及这些线对的 32,611 个异网线孔组合中，最小边缘间距为 9.492 mil。这里排除地孔及同一差分对自身的过孔。这一距离只衡量过孔避空风险。

- SSRX0 两根线各走两枚信号过孔，计入孔壁后各约 36.8895 mm。HSD0 的两个过孔共同平移，同时移动附近一枚地孔。HSD0 六条端点路径换层顺序保持，长度变化均小于 0.00001 mm。
- DP14 在默认 7.656 mil 网格上未找到可行方案，6 mil 网格找到的候选未通过全部约束，8 mil 网格通过。SSRX1 在 9 mil 网格上找到合格的两次成对换层方案，调整一枚邻近地孔。网格均由工具按线对节距和孔径生成。
- 相对去线前的保存版，重布的 26 根线中最大增长约 2.07%。全板未耦合中段合计由 4.4 mm 降至 0.7 mm。25 处回流均在 100 mil 内，最远为 98.6 mil。其中 `$1N5458` 和 `$1N5455` 的最近回流距离分别由 68.3 增至 72.2 mil、由 47.4 增至 51.4 mil。
- [加严后的 Freerouting 冻结检查](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/physical-wide/report.json)保留上述相同数量的提示，间距违规为 0。铜内接触登记后仍有未连提示的网络为 GND、VCC_1V、VCC_3V3。候选共 1,399 段线、196 个过孔，盘中孔仍为 29 个。当前在线板继续使用原保存版。

[独立复算汇总](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/verification.json)包含每条路径的前后长度、各回流位置、间距下限和三种导入方式的违规统计。相同输入与参数再次[独立运行](file:///E:/HomeProject/free-router/runs/vl822-open-20261212/route-repeat/report.json)，两次输出铜线的 SHA-256 均为 `3821ec81d623b786f0f64663ac8cd7882170faba6325a14e0a3593ce336787f7`。

## 算法与限制

- [联合寻路](file:///E:/HomeProject/free-router/free_router/coupled_maze.py)按方向、两线顺序、层、累计换层次数和待让位网络搜索。格点以两端中一个器件的两引脚中心为基准。每个转弯生成两根等间距的偏移线，每次换层同时放置一对过孔。短距离可在焊盘扇出区内直连。反向排列的连接器还有专门的跨层搜索。多组网格分配同一份搜索预算。
- [控制线重布](file:///E:/HomeProject/free-router/free_router/control_maze.py)只允许普通信号让位，保留网络的端点、过孔、分支和线宽。先一起拆除受影响的连续线段，再尝试不同的重接顺序。最多同时处理 3 个阻挡对象、8 段连续路径和 6 种顺序。所有端点组合从原始快照累计核算增长，默认不超过 5% 且不超过 1 mm。
- [冲突重试](file:///E:/HomeProject/free-router/free_router/route_pairs.py)可释放搜索实际撞到的已布线对。固定预布线、锁定网络和不支持的分支拓扑不得作为整对拆除的候选。释放后禁止增加换层次数、降低耦合指标或超过增长上限。对未完成的目标网，原有的部分走线连同另一根线一起重算。若触发成组移件，还会释放被移动器件两端的差分对，连通的一侧仍须通过回归检查。
- [回流检查](file:///E:/HomeProject/free-router/free_router/route_returns.py)允许挪动不接焊盘和走线的独立地孔。两侧参考不同地层、需要地孔且周围缺少回流时，可在模型中确认两层地铜都有覆盖的区域补孔。会复核间距、同网孔盘和回流。实际地铜须在编辑器重铺后核对。
- `--reference-gap` 以 mil 为单位，要求成对信号走线边缘与其他网络的非地过孔铜环边缘保持指定距离。它用于有地参考层的设计，默认只执行原设计的间距要求。它覆盖走线与过孔的两种插入顺序，排除同一对自己的扇出孔。焊盘避空、切割线和真实铺铜轮廓仍需独立检查。

## 复现

在仓库根目录运行以下 PowerShell 命令。需要本机已有的工程快照、叠层和通道文件。样本生成与真实路由分开执行，路由命令不读取 `withheld.json`。每次输出目录应为新目录。

```powershell
$root = "runs/open-local-$(Get-Date -Format yyyyMMdd-HHmmss)"
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$lib = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
python -B -m bench.withhold_pairs --work $src --out "$root/input" `
  --pairs DP15 DP5 DP17 DP1 DP3 DP11 DP9 DP2 DP7 DP10 DP13 DP18
python -B -m free_router route-pairs --work "$root/input" `
  --layer-z "$lib/p4-3313-z.json" --channels $channels --out "$root/candidate"
python -B -m free_router route-pairs --work "$root/input" `
  --layer-z "$lib/p4-3313-z.json" --channels $channels `
  --reference-gap 9.35 --budget 80000 --backtracks 0 --out "$root/wide"
```

对实际未布通的板，直接将 `--work` 指向含板数据、DSN、编辑器间距矩阵、布局规格和当前走线的目录。可用 `--channels` 提供显式通道和预算，省略时工具尝试从成对的两脚阻容推导通道。如果有多种孔规格，可用 `--via-size` 显式提供外径和钻孔直径。支持 `--via-limit`、`--lock-net`、`--no-controls`、`--budget`、`--backtracks` 和 `--relief-limit`。传入与原始缺线快照匹配的 `--native-source` 可额外输出按对象 ID 绑定的补丁。

```powershell
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
python -B -m free_router freeze --work "$root/candidate" --body-contacts `
  --router "$lib/p4-lock-bottom-north/guided-layered.jar" `
  --dsn-prep 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py' `
  --out "$root/physical"
python -B -m free_router freeze --work "$root/wide" --body-contacts `
  --router "$lib/p4-lock-bottom-north/guided-layered.jar" `
  --dsn-prep 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py' `
  --out "$root/physical-wide"
```

要复现 57 条网络的混合样本，在上述命令定义的同一环境运行以下命令。[缺线清单](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/input-57/withheld.json)仅由样本生成器写出。单独复现[普通信号测试](file:///E:/HomeProject/free-router/runs/vl822-mixed-20261212/signals-final/report.json)可省略生成命令的 `--pairs` 部分并使用新的输出目录。

```powershell
$nets = python -B -c "from free_router.control_maze import eligible; from free_router.io_easyeda import load_workdir; print(*sorted(eligible(load_workdir('$src'),())),sep=chr(10))"
python -B -m bench.withhold_pairs --work $src --out "$root/mixed-input" `
  --pairs DP15 DP5 DP17 DP1 DP3 DP11 DP9 DP2 DP7 DP10 DP13 DP18 --nets $nets
python -B -m free_router route-pairs --work "$root/mixed-input" `
  --layer-z "$lib/p4-3313-z.json" --channels $channels `
  --reference-gap 9.35 --budget 80000 --backtracks 0 --out "$root/mixed"
python -B -m free_router freeze --work "$root/mixed" --body-contacts `
  --router "$lib/p4-lock-bottom-north/guided-layered.jar" `
  --dsn-prep 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py' `
  --out "$root/mixed-physical"
```

已知限制包括弧线、多分支差分主目标、两端没有共同器件的差分网，以及需要自动布通电源或其他受保护网络的板。超限或未找到完整路径时保留诊断，不输出半成品铜线。全板的阻抗、损耗、串扰、制造公差及眼图仍需另外验证。
