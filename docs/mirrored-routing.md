# 55 mm 六层 VL822 的 73 网重布和布局偏移对照

后续的[100 网自动重布](file:///E:/HomeProject/free-router/docs/outer-routing.md)增加了 11 条普通信号、12 条单面局部网络和 4 条端口供电。本文保留 73 网试验的基线与复现步骤。

**工具在两种输入下都自动接通了全部 20 对差分线和 33 条普通信号。** [原布局](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/audit-final.json)无需移动器件。[偏移布局](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/audit-adaptive.json)中，两颗电容先人为偏移，工具从失败记录中选中这组器件并自动调整。两种结果均为离线候选。立创 EDA 保存版保持原样。

## 输入和复核

启用新增悬空检查后，[第五次完整导出](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/route-checked/report.json)与[前四次](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/verification.json)的走线哈希一致。[最终读盘报告](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/audit-checked.json)中的 73 个改线网名与输入删线集合逐项一致，50 个新增或移动孔的数量及最小间距与导出报告相符。该版本通过本机 357 项测试。

从[保存版快照](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit)的 104 条已布网络中删除 73 条，包括之前保留的 HSD0 镜像分支。共删除 892 段走线、51 个孔、7 条预布线和 3 个过孔提示。测试副本还删除了 DSN 中全部 1,665 条重复布线记录。未删除的 31 条网包括电源、地、晶振和其他受保护信号。保留原板轮廓、器件、叠层、平面开窗和设计规则。允许移动符合回流和几何约束的地孔。

[输入清单](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/input-stripped/withheld.json)记录删减数量和原始文件哈希。[独立读盘复核](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)重新建立铜连通图，核对来源、缺线集合、保护区外的编辑、器件刚性位移、换层顺序和三份冻结报告。镜像端点按焊盘类型重新分组，逐一核对孔坐标和孔壁跨度。复核与求解器共享几何库，另用 Freerouting 做冻结检查。

| 指标 | 原布局和偏移恢复布局 |
| --- | --- |
| 目标网、待连接组 | 73 条全部接通，84 组降至 0，悬空铜岛 0 |
| 19 对点对点信号 | 最大含孔壁对内差 0.02356 mm，SSRX0 两腿各约 36.721 mm |
| HSD0 两组端点 | 表贴端 0.21749 mm，通孔端 1.07301 mm，均低于 1.27 mm |
| HSD0 编辑器平面总长差 | 0.22098 mm，限值 0.254 mm |
| 5 条跨电容 TX 通道 | 最大对内差 0.00102 mm |
| 模型检查 | 24 处回流均有匹配，未配对换层 0，未耦合中段合计 0 mm |
| 走线与无关非地过孔 | 最小边距 9.399 mil，目标 9.35 mil |
| 新增或移动的 50 个孔 | 孔边最小间距 14.2 mil，规则 11.8 mil。钻孔至通孔焊盘铜边最小距离 21.526 mil |
| 整板铜线 | 1,384 段、193 孔。原板 29 处贴片焊盘钻孔重叠仍在，本批目标无新增 |
| 三种冻结导入 | 原始、登记接触、铜体接触均无 `clearance` 或 `holeClearance` 违规 |

[四次原布局输出比对](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/verification.json)涵盖显式通道、自动推断通道以及剔除 DSN 旧走线前后的试验。四份走线文件 SHA-256 一致。试验用的 [HSD0 单对重布](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/audit-isolated.json)还验证了只拆一条相邻控制网的情形，IN_CC1 增长 0.10521 mm，换层方式不变。

## 搜索器改动

1. [调度与拆线](file:///E:/HomeProject/free-router/free_router/route_pairs.py)把共用连接器的反序线对安排到横向走线之后、普通出线之前。原布局下 DP5 找不到安全地孔位置时，工具延后 DP8 并重试。SSRX0 借助一枚地孔平移 2 mil 取得出口。
2. [镜像分支](file:///E:/HomeProject/free-router/free_router/branch_route.py)按器件、焊盘类型和排布方向识别拓扑。支持每腿一个顶层源端、同一连接器的一枚顶层触点和一枚反序通孔触点。要求两腿均为空线，禁止覆盖已布和锁定网络。联合寻路优先在源端附近换层，再放宽到全局。两腿均沿顶层、底层、顶层的顺序连接。对表贴端核对两次过孔，对通孔端核对一次过孔及一次引脚孔壁。
3. [布局调整](file:///E:/HomeProject/free-router/free_router/layout_relief.py)在直接阻挡之外追查两段连续的冲突记录。只有前序已经走出的差分对、可定位的连接器出口及后续失败对之间均有阻挡证据时，才把上游串联器件列为间接调整对象。每次平移后重新寻路，不复用原位置的铜线缓存。
4. [回流补孔](file:///E:/HomeProject/free-router/free_router/route_returns.py)检查导出地层的开窗、焊盘完整覆盖和八边形线孔避让。粗角度采样无解时才细搜局部区域。[冻结导入](file:///E:/HomeProject/free-router/free_router/freeze.py)在检查副本中补齐不同直径的圆形贯穿焊盘栈。钻孔尺寸另按走线数据和编辑器规则检查。
5. 启用 `--check-clearance` 时，导出程序还在铜体接触报告中检查重布网络的未连和悬空提示，并按 DSN 原点、单位和坐标舍入核对新增或移动的过孔。任一检查失败只保留诊断文件，禁止发布候选走线和补丁。[早期地孔样本](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/route-pair/physical/bodies/physical.json)虽然通过间距检查，新增 GND 孔却在旧平面开窗内。新版复核能拒绝该样本。[移件版附加复核](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/audit-adaptive-landings.json)覆盖全部 73 网及 50 个新增或移动孔。

## 布局偏移对照

[扰动输入](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/input-shift/withheld.json)将 CTX9、CTX10 的 Y 从 1706.4 mil 改到 1694.4 mil。[禁止移件](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/route-perturbed/report.json)时三轮分别停在 DP15、DP5、DP16。[允许移件](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/route-adaptive/report.json)时，工具发现 DP19 阻挡 DP17 的首选通道，DP17 的替代路径又阻挡 DP15。它保留独立的 DP8 延后决定，把两颗电容向 Y 正方向平移 8 mil，最终为 1702.4 mil。TX0 两腿均约 23.714 mm。程序未取用未偏移的器件坐标作为目的地。

## 适用边界

- HSD0 用到两个 15/7 mil 的过孔（外径 0.381 mm，孔径 0.1778 mm），来自编辑器最小值。默认规格为 18/8 mil。需核对实际制板工艺。入口和连接器过孔分别成对。
- 原板 HSD0 两组端点最大差约 0.947 mm。候选虽然消除了换层不对称，但最差端点增至 1.073 mm，连接器两触点间的含孔壁路径从约 5.685 / 1.479 mm 增至 7.531 / 6.240 mm。原板替换检查还拒绝分层失衡增大和路径增长。保留原板，不自动覆盖。
- [冻结报告](file:///E:/HomeProject/free-router/runs/vl822-mirrored-20261212/route-final/physical/report.json)原始导入仍有 5 组未连、32 条线端和 5 个孔悬空提示。铜体接触模型剩 GND、VCC_1V、VCC_3V3 三组平面提示及 22 条线端提示，与保存版同口径一致。尚未在立创 EDA 重铺、做原生 DRC 或验证实际阻抗与眼图。

## 复现原布局与偏移试验

以下命令从项目根目录执行。每次使用独立的输出目录。脚本仅在基准副本中清除预布线提示。

```powershell
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$base = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$z = "$base/p4-3313-z.json"
$jar = "$base/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$out = 'runs/mirrored-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
$nets = python -B -c "from free_router.control_maze import eligible;from free_router.io_easyeda import load_workdir;print(*sorted(eligible(load_workdir('$source'),())),sep=chr(10))"
$pairs = 1..20 | ForEach-Object { "DP$_" }
foreach ($test in 'original','shift') {
    $offset = @()
    if ($test -eq 'shift') { $offset = @('--shift-components','0','-12','CTX9','CTX10') }
    $inputDir = "$out/input-$test"
    $result = "$out/route-$test"
    python -B -m bench.withhold_pairs --work $source --out $inputDir --strip-route-hints --pairs $pairs --nets $nets @offset
    if ($LASTEXITCODE -ne 0) { throw 'Fixture failed' }
    python -B -m free_router route-pairs --work $inputDir --layer-z $z --reference-gap 9.35 --budget 80000 --relief-limit 5 --backtracks 0 --check-clearance $jar $prep --out $result
    if ($LASTEXITCODE -ne 0) { throw 'Routing failed' }
    python -B -m bench.audit_pair_trial --source $source --fixture $inputDir --routed $result --physical "$result/physical" --layer-z $z --channels $channels --out "$out/audit-$test.json"
    if ($LASTEXITCODE -ne 0) { throw 'Audit failed' }
}
```

固定布局对照使用相同偏移输入，增加 `--placement-limit 0` 并另选输出目录。回归测试运行 `python -B -m unittest discover -s tests`。依赖本地快照的测试在缺少数据时跳过。
