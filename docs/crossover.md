# 差分对换层交叉与已布通板的自动缩短

后续的[73 网试验](file:///E:/HomeProject/free-router/docs/mirrored-routing.md)把本文保留的 HSD0 镜像分支也删除，重新建立两组端点的对称换层路径。

**在同一份 55 × 55 mm 六层 VL822 缺线样本上，HSD3 每根的含孔壁长度从 42.734 mm 降到 27.859 mm。** 19 对点对点差分线和 33 条普通信号都重新接通。若从已经布通的上一版出发，限制其他铜线和器件不动，工具选出另一条 27.827 mm 的路径。

## 两组独立试验

| 指标 | [上一版缺线重布](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/audit-71h.json) | [本版缺线重布](file:///E:/HomeProject/free-router/runs/vl822-crossover-20261212/audit-gated.json) | [仅缩短上一版](file:///E:/HomeProject/free-router/runs/vl822-crossover-20261212/audit-compact.json) |
| --- | ---: | ---: | ---: |
| 输入中删除的网络 | 71 | 71 | 0 |
| HSD3 每根含孔壁长度 | 42.734 mm | 27.859 mm | 27.827 mm |
| HSD3 每根换层方式 | 2 枚过孔 | 1 枚过孔和 1 个通孔引脚 | 2 枚过孔 |
| HSD3 分层长度差 | 0.49 mm | 0.77 mm | 0.48 mm |
| HSD3 两腿总长差 | < 0.000001 mm | < 0.000001 mm | < 0.000001 mm |
| 整板线段和过孔 | 1380 段、194 孔 | 1343 段、191 孔 | 1352 段、194 孔 |
| 需检查的回流点 | 25 | 23 | 25 |
| 三种冻结检查的线距、孔距违规 | 0 | 0 | 0 |

两组试验分别从[删除 856 段线和 48 个孔的输入](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/input-71/withheld.json)和[上一版已布通的输出](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/route-71h/report.json)开始。后者保留了 71 条网络的原路径。两者均固定器件位置，保留电源、地和 HSD0 分支，允许缺线试验按规则微调过孔。两种长度差都来自版图模型，极小的数值只描述计算精度。

- 缺线重布先处理 SSRX0 的回层冲突，移动 HSD0 的一对过孔和附近地孔。SSRX0 各 36.721 mm，各两枚信号孔。HSD0 六条端点路径的换层顺序不变，最大长度变化小于 0.000004 mm。
- 80 组待连接焊盘降至 0，铜连通图无悬空。19 对均对称换层，最大对内差 0.02356 mm，中段未耦合长度合计 0 mm。5 条串联 TX 通道最大差 0.00102 mm。55,923 个线孔组合的最小异网非地孔边缘间距为 9.399 mil，要求 9.35 mil。
- 相对[编辑器保存版](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit)，HSD3 每根仍长约 0.582 mm。19 对中最大增量为 DP6 的 1.837 mm，普通信号 51 条端点路径中最大增量为 USBOC4 的 3.333 mm。
- 已布通板的[搜索报告](file:///E:/HomeProject/free-router/runs/vl822-crossover-20261212/route-compact/report.json)记录了 HSD3、HSD1 和 SSRX0。只有 HSD3 找到了符合条件的更短路径。第二对过孔各反向移动 1 mil，分层长度差从候选的 0.53 mm 调到 0.48 mm。其余网络的线和孔逐项核对不变。

[复跑校验](file:///E:/HomeProject/free-router/runs/vl822-crossover-20261212/verification.json)覆盖四次缺线重布和三次已布通板缩短。每组的导出文件逐项哈希一致，包含自动推导与显式通道表两种输入方式。

## 搜索和验收

[双线换层](file:///E:/HomeProject/free-router/free_router/crossover.py)从贴片端与通孔端的焊盘排列判断是否需要反转横向顺序。两条线沿前进方向错开过孔，在两层分别做斜向引出，保持原网名和引脚对应关系。可从反面接通镀通孔，也可成对返回原层。只在允许顶底两层并且孔径明确时启用。

固定布线搜索耗尽后，[联合重布](file:///E:/HomeProject/free-router/free_router/route_pairs.py)按实际阻挡记录重试，搜索状态同时携带受影响的普通线和可移动地孔。初步路线形成后重接控制线、核查原有端点、回流和铜连通性。[独立几何测试](file:///E:/HomeProject/free-router/tests/test_crossover.py)覆盖八个方向、两种极性顺序、两种换层方向，以及两根控制线和地孔一起挡住出口的情况。锁定网络或搜索失败时保留输入。

`--shorten` 只接收完整连通板。按现有平面路径相对 45 度直达路径的多余长度排序，当前适用范围为贴片端到反序通孔排、两腿各自已有过孔的点对点差分对。锁定、预布、分支和不可测对象跳过。新路径两腿都要缩短，过孔数和换层次数不增加，分层差、未配对过孔数和中段未耦合长度不恶化。端到端偏差、串联通道、铜间距和回流都要通过。没有可接受的改善时保留原板，不导出新铜线。

[普通走线间距检查](file:///E:/HomeProject/free-router/free_router/spacing.py)使用八边形包络估算折角间距，另计非 45 度线段的法向投影。旧模型在 USBPE3 与 20 mil 电源线的折角算出 6.171 mil，实际冻结检查为 5.330 mil，低于 6.05 mil。新模型在搜索时识别出同一冲突，仅 USBPE3 的几何发生变化，间距增加至 6.161 mil。[旧候选复查](file:///E:/HomeProject/free-router/runs/vl822-crossover-20261212/review-negative/review.json)在三种模式下分别报告两条违规。

`--check-clearance ROUTER DSN_PREP` 在正式导出前用 Freerouting 分别检查原始导入、登记焊盘接触和登记同网铜内接触。三次检查的 DSN 和报告均校验 SHA-256。任一模式的线距或孔距违规、检查超时或文件不匹配都会阻止导出。诊断目录 `trial` 和 `physical` 留作排查。成功时输出根目录才有正式的 `tracks.json`，并在传入原生源文件时发布补丁。检查失败后当前命令停止，不自动修复所有类型的违规。

## 复现

在仓库根目录运行。下例使用已保存的本地试验样本和带物理检查功能的 Freerouting。第一步自动推导串联链，复核时另用外部通道表。

```powershell
$lib = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$source = 'runs/vl822-joint-20261212/junctionverified-audit'
$prior = 'runs/vl822-layout-20261212'
$out = "runs/replay-crossover-$(Get-Date -Format yyyyMMdd-HHmmss)"
$jar = "$lib/p4-lock-bottom-north/guided-layered.jar"
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$z = "$lib/p4-3313-z.json"
$channels = 'runs/vl822-tool-limit-20261212/channels.json'
python -B -m free_router route-pairs --work "$prior/input-71" --layer-z $z `
  --reference-gap 9.35 --budget 80000 --relief-limit 5 --backtracks 0 `
  --check-clearance $jar $prep --out "$out/open"
if ($LASTEXITCODE -ne 0) { throw 'Open routing failed' }
python -B -m bench.audit_pair_trial --source $source --fixture "$prior/input-71" `
  --routed "$out/open" --physical "$out/open/physical" --layer-z $z `
  --channels $channels --out "$out/open-audit.json"
python -B -m free_router route-pairs --work "$prior/route-71h" --layer-z $z `
  --shorten --reference-gap 9.35 --budget 12000 --check-clearance $jar $prep --out "$out/short"
if ($LASTEXITCODE -ne 0) { throw 'Shortening failed' }
python -B -m bench.audit_pair_trial --source "$prior/route-71h" --routed "$out/short" `
  --physical "$out/short/physical" --layer-z $z --channels $channels --out "$out/short-audit.json"
```

## 仍需核对

冻结检查只把线距和孔距作为导出条件。原始导入有 5 组未连、32 条线端和 5 个孔悬空提示。登记同网铜内接触后剩 GND、VCC_1V、VCC_3V3 三组平面网络和 22 条线端提示，与保存版同口径一致。全板保留原有 29 处表贴焊盘与孔钻重叠记录，本次重布目标没有新增孔落焊盘。HSD0 镜像分支仍有一处过孔配对告警。上述候选均为本地试验，未写入立创 EDA，尚需编辑器重铺、原生 DRC 和板级实测。
