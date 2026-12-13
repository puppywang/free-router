# 多网络联合布线与器件微调

在 55 × 55 mm 六层 VL822 实例上，工具从一份已布通的旧板出发，自动选择 6 对信号、重接两条控制线、调整 2 颗电容及相关过孔。本页记录第一阶段。后续已消除 HSD1 分层告警和 Freerouting 的间距诊断，最新保存版只剩 HSD0 换层位置告警。参见[分支优化与物理检查](file:///E:/HomeProject/free-router/docs/branch-refinement.md)。

## 搜索和保护条件

- P0。遇到走线障碍时，先查找与障碍相连的过孔。邻近差分对沿原走线成组滑孔，检查各分支全部端点的换层顺序，长度变化上限为 0.001 mm。单独的地孔需要有双地平面，且不能与其他走线或焊盘接触。开启 `--control-relief` 时，可拆除相邻两条普通信号的短扇出，重新选择其过孔和引线。现阶段要求控制网为 2 或 3 个端点、短扇出及两层连接，所有端点换层次序保持一致，任一路径最多增长 1 mm 且受相对增长限制。电源、时钟、差分和用户声明的关键网络不参与控制线让路。
- P1。`--joint` 根据同一对两侧的焊盘推导局部方向，同时生成两腿、共用的折弯顺序和过孔位置。当前支持斜向出线到通孔连接器、同侧串联器件，以及相邻控制线可调的斜向表贴出线。用实际跨层序列计算孔壁长度，按缺少的长度在短腿上试放 45° 调长段。通道文件按物理极性合计串联器件两边的铜长。
- P2。`--compact` 在仍有告警的成对路径上联合缩短绕行段，避开分支点和过孔。`--shunts` 允许移动接地的两端无源器件，搜索同时检验器件外形、焊盘和铜线。支持缩短支路，以及平移阻塞通道、原有地孔位于焊盘中心的去耦电容。后者保持原有孔与焊盘的关系，电源引线不加长，供电孔至焊盘的距离不缩小。普通支路默认移动上限 120 mil，去耦电容另限 60 mil。
- `--lock-net` 和 `--lock-part` 可重复指定。未声明为关键的高速网络可能被分类为普通信号，工程应在分析规则中声明关键网，或显式锁定。控制线重布需要立创不同对象间的安全间距矩阵，缺失时可用 `--drc-rules` 指定同一工程的规则导出。矩阵中的线到线、线到孔盘、孔盘到孔盘要求分别检查。
- 通过初筛后复核整板连通、悬空、分层、换层位置、总长度增长、参考平面和回流。默认每腿最多增长 5%，每项联合搜索上限为 40,000 次几何检查。受支持拓扑和搜索空间均有边界。失败原因、排除项和采用的几何操作写入报告。

## 重跑 VL822

下列命令从仓库根目录运行。输入快照、JAR、历史候选和编辑器导出位于本机，未随源码分发。每次选择一个新的输出目录。

```powershell
$earlier = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$old = 'runs/vl822-pair-repair-20261212'
$case = 'runs/vl822-joint-20261212'
$jar = "$earlier/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$settings = @('--work', "$old/final-audit", '--layer-z', "$earlier/p4-3313-z.json",
              '--channels', 'runs/vl822-tool-limit-20261212/channels.json',
              '--drc-rules', "$old/work/drc_rules.json", '--native-source', "$old/final.source",
              '--joint', '--control-relief', '--compact', '--shunts')

# 复核本轮新生成的试布文件，要求逐项匹配保存后读回
$cases = (Get-ChildItem -Directory -Path "$case/fresh-search" -Filter 'trial-*').FullName
python -B -m free_router refine @settings --reuse $cases --readback-source "$case/verified.source" --out "$case/check-again"

# 也可重新调用本地路由器。不同候选须重新验证
python -B -m free_router refine @settings --router $jar --dsn-prep $prep --out "$case/new-run"

# 冻结读回整板，生成原始和焊盘内部端点对齐两份 DSN，分别执行物理检查
python -B -m free_router freeze --work "$case/verified-audit" --dsn-prep $prep --router $jar --out "$case/compare-again"
```

只用联合搜索时可以省略路由器和试布目录。当前基线必须是由直线段组成的已连通整板，并具有可解析的焊盘、板层和差分定义。跨电容验收需要通道文件。默认按告警选取目标，可用 `--pair` 显式选取点对点信号。当前只对多分支信号做邻线保护，尚未支持把它们作为主搜索目标。

## 文件与编辑器验收

`report.json` 记录输入哈希、候选选择、与原板的指标对照和拒绝原因。接受了器件移动时，`moves.json` 与 `tracks.json` 必须一起使用。`--native-source` 输出绑定 PCB 标识、源文件指纹及原对象 ID 的 `patch.json`，将涉及新增铜线的连续共线段预合并，保留分叉、孔位和线宽变化。工具只生成本地文件。它不会打开编辑器或自动保存。

`--readback-source` 对一份已经读回的 PCB 验证器件记录及铜线多重集。正反向线段等价，坐标最大差容许 0.00005 mil 及浮点余量，多余线段、缺失对象或歧义均会失败。该选项不检查实际铺铜和规则。实际导入还应核对锁定状态、源版本和 BOM，重建铺铜后运行立创 DRC。在本例中，命令组内曾出现旧铺铜记录，回滚也曾留下被编辑器自动合并过的线段。每次提交或回滚均应读回检查。只有实际重铺、原生 DRC 和独立连通及路径复核都通过后才保存。

## 2026-12-12 实测

| 指标 | 旧板 | 保存后 |
| --- | ---: | ---: |
| 走线段 / 过孔 | 1494 / 202 | 1448 / 200 |
| 几何告警 | 9 | 2 |
| 未耦合中段合计 | 94.9 mm | 4.4 mm |
| 两腿分层长度不匹配合计 | 44.4 mm | 5.0 mm |
| 位置未配对过孔 | 19 | 1 |
| SSRX0 未耦合中段 | 32.317 mm | 0 mm |
| USB1 发送电容前未耦合中段 | 13.841 mm | 0 mm |
| USB0 发送电容前未耦合中段 | 9.648 mm | 0 mm |
| HSD3 未耦合中段 | 6.063 mm | 0.699 mm |
| CX1 晶振支路 | 3.89 mm | 2.92 mm |

SSRX0 两腿均经 2 个信号过孔，按 3313 标称铜层中心高度计算，每腿约 36.894 mm，差约 0.000004 mm。USB1 发送通道几何长度差约 0.00363 mm。25 个需检查的换层点都在 100 mil 内找到了回流。6 组相邻控制线端点的换层顺序未变，最大增量为 0.543 mm。CV14 保留了已有的接地焊盘内过孔，供电短线从 28.13 mil 缩至 27.38 mil。CX1 和 CV14 的移动量分别约为 1.87 mm 和 0.63 mm，BOM 未变。

[验收汇总](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/acceptance.json)、[立创保存凭据](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-receipt.json)、[原生 DRC](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-audit/drc.json)、[读回铜线及控制线复核](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-audit/summary.json)、[独立分层审计](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-audit/layered.json)。

使用[历史候选](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/verified-replay/report.json)和[本轮新生成的候选](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/fresh-verified/report.json)分别重放，生成的整板走线文件 SHA-256 相同。新一批候选生成时，旧进程在后续布局阶段遇到模块更新冲突。运行端已改为开始搜索前载入联合优化模块，所有候选用同一版本重新复核。独立从零运行仍受路由器时限和可选拓扑影响。

### 第一阶段结束时的待查项

HSD0 为 USB-C 多分支，连接器附近还有一个按位置未配对的过孔。HSD1 两腿分层差 1.23 mm，超过 1.0 mm 的分析阈值。两对均通过既有端点长度差与换层方案复核。几何验收采用标称叠层，未实测阻抗、串扰、眼图、晶振起振余量和实物制造公差。

[冻结导入对照](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/freeze-verified/report.json)中，Freerouting 物理 DRC 对原始 DSN 给出 19 组未连诊断、42 条线端和 21 个过孔悬空诊断，另有 225 项间距诊断。实验分支只允许在原有同网焊盘铜内修正线端，保留孔位和焊盘外走线，线端诊断减至 16 条。两份结果的间距项目逐项一致。严格导入与立创结果的其余差异仍需逐项核查，不能据此视为量产验收通过。
