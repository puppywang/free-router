# 可翻转接口与晶振的联合布局和布线

`route-link` 从未布线的扁平 DSN 开始，自动识别主控、串联电阻、保护芯片和交错排列的正反插触点。可叠加晶振和负载电容的联合搜索。每次尝试都保持板框、主控、接口和其他非授权器件固定。每个输出目录保存一套独立快照，源工程和在线文档保持不变。

## 两块四层板的 USB 对照试验

在 RC4 AIO 与 H723 上，原有 USB 的四条物理网络合计各有 9 个过孔。这里的比较基准来自旧铜线的只读统计。搜索只用板图、原理图、布局规则和原始 DSN，起点为零走线、零过孔。两板来自同一系列，主控和周边不同，共用相同的接口拓扑。

| 原始输入 | 全板网数 | 线段 / 过孔 | B6/B7 中心线长度 mm | A6/A7 中心线长度 mm | 最大端到端差 mm | 其余 SI 提示 |
| --- | ---: | ---: | --- | --- | ---: | ---: |
| [RC4 AIO](file:///E:/HomeProject/free-router/runs/xboard-20261212/rc.html) | 59 | 1068 / 222 | 34.77639 / 34.71618 | 37.10321 / 37.04300 | 0.060214 | 14 |
| [H723](file:///E:/HomeProject/free-router/runs/xboard-20261212/h.html) | 58 | 961 / 187 | 34.28177 / 34.20314 | 36.60858 / 36.52996 | 0.078628 | 7 |

表中每行代表一次仅指定 USB 优先的整板自动布线。两种插入方向均通过 0.127 mm 的试验限值，四条 USB 网络全在顶层，0 个过孔，0 条 USB SI 提示。独立进程重新导入原始孔径的冻结 DSN，各为 0 未连、0 违规。查看 [RC4 复核数据](file:///E:/HomeProject/free-router/runs/xboard-20261212/review-rc.json) 与 [H723 复核数据](file:///E:/HomeProject/free-router/runs/xboard-20261212/review-h.json)。

位移上限默认不设。为验证约束，第二次分别将每个器件中心的最大平移限制为 18 和 44 mm，结果与上表对应的走线文件 SHA-256 一致。RC4 的 R12、R13、U9 分别移动 5.18、17.58、1.02 mm。H723 分别移动 22.92、22.88、43.65 mm，属于大幅重新布局。H723 限制为 2 mm 时，当前候选集为空，工具停止并保留[未通过记录](file:///E:/HomeProject/free-router/runs/xboard-20261212/h-local-only/report.json)。这项限制只约束平移，旋转以 90° 为步进。

## 晶振协同试验

在同一未布线输入上启用 `--clock`，两块板都在第二轮通过。两条晶振网络和四条 USB 网络全部保留在顶层，没有过孔和本工具的 SI 提示。USB 两种方向的中心线长度与上表相同。独立重新导入冻结铜线后，原始孔径模型仍为 0 未连、0 违规。下表按主控至晶振、晶振至负载电容的顺序列出每段中心线长度。

| 协同候选 | 全板线段 / 过孔 | HSE_IN mm | HSE_OUT mm | 其余 SI 提示 |
| --- | ---: | --- | --- | --- |
| [RC4 AIO 晶振](file:///E:/HomeProject/free-router/runs/xboard-20261212/rc-final.html#clock) | 1020 / 217 | 4.720 + 2.815 | 2.804 + 2.582 | 9 条，含 CAN 与 SWCLK |
| [H723 晶振](file:///E:/HomeProject/free-router/runs/xboard-20261212/h-final.html#clock) | 987 / 190 | 5.826 + 2.691 | 5.634 + 2.983 | 10 条，含 CAN 与 SWCLK |

**RC4 AIO** 的第一轮留下 VCORE 的 U1.103，第二轮改变 C20 位置和方向，整板布通。C5 移动 9.19 mm，其供电焊盘到 U1.17 的直线距离从 7.225 缩至 4.557 mm。HSE_OUT 从 2 个过孔降到 0 个，通向负载电容的支路由约 12.95 mm 缩到 2.58 mm。相对上表减少 5 个过孔和 5 条 SI 提示。可查看[两次尝试](file:///E:/HomeProject/free-router/runs/xboard-20261212/rc-crystal/report.json)、[完整复核](file:///E:/HomeProject/free-router/runs/xboard-20261212/review-rc-final.json)或[整板快照](file:///E:/HomeProject/free-router/runs/xboard-20261212/rc-crystal/attempt-02/)。

**H723** 的早期两轮试验有一次断在 CC1 的 U9.4。启用接口重试后，14 轮预算的整板尝试留下 +5V_USB 的 U9.5，工具在相同布局下将两条 USB 支线各收短 4.5 mil，重新布线并通过。R20 中心偏移 0.757 mm，信号焊盘到 U1.35 的直线距离从 2.420 增至 2.474 mm。底层地铜由 21 个区域减至 1 个，主区保持 5122.8935 mm²。与上表相比，HSE_IN 的总铜长从 7.50 增至 8.52 mm，HSE_OUT 从 11.58 降至 8.62 mm，全板多 3 个过孔和 3 条 SI 提示。若主要关注全板过孔和 SI 提示数，可优先看上表 H723。可查看[断点及重试](file:///E:/HomeProject/free-router/runs/xboard-20261212/h-release/report.json)、[完整复核](file:///E:/HomeProject/free-router/runs/xboard-20261212/review-h-final.json)或[整板快照](file:///E:/HomeProject/free-router/runs/xboard-20261212/h-release/attempt-02/)。

## 搜索与验收

1. [扁平 DSN 处理](file:///E:/HomeProject/free-router/free_router/flat_layout.py) 将无位号的引脚按网络和坐标与编辑器绑定，拒绝非唯一匹配、锁定或编组器件、已有布线及未知铜形。按原始焊盘形状平移和旋转，读回旋转后所有顶点，并检查其他 DSN 引脚保持原样。
2. [正反插接口求解](file:///E:/HomeProject/free-router/free_router/mirrored_link.py) 根据主控和接口局部坐标生成候选，调用双线联合搜索，限制焊盘出线方向。主控至串联电阻、电阻至保护芯片分别寻路。交错触点采用两条等附加长度的分支，整板完成后按实际过孔位置同步收短。若保护芯片或接口有孤立焊盘，工具可在下一轮先收短两侧支线并重布其余网络。
3. [晶振求解](file:///E:/HomeProject/free-router/free_router/crystal_route.py) 在主控附近搜索晶振朝向和两颗对地负载电容，预布两条无过孔路径。主控到晶振限长 6.35 mm，晶振到负载限长 3 mm。遇阻时每个布局最多移动一个额外无源件。去耦电容的供电焊盘必须靠近其主控引脚。单主控引脚对地电阻限定中心移动至多 100 mil，信号焊盘到对应引脚至多 120 mil。以上限值用于本轮工程试验。
4. [整板任务](file:///E:/HomeProject/free-router/free_router/link_job.py) 校验准备后的 DSN 与项目规则逐网一致，冻结已验证的关键信号，交给支持精确铜形和哈希校验的 Freerouting 分支完成其余网络。SES 仅包含后者。回放会重新组合前后两部分，验证所有非平面网络的显式铜连通性、过孔落点、钻孔间距和两档网格的内层平面接入。
5. [独立复核](file:///E:/HomeProject/free-router/bench/audit_link.py) 校验输入及产物哈希，从原始坐标重建布局，并将 SES 和支线调整结果与整板走线逐段比较。[中心线测量](file:///E:/HomeProject/free-router/free_router/link_paths.py) 对每个网络构建无环连通树，要求每个焊盘有唯一对应顶点，逐一检查两种插入方向均经过保护焊盘。长度计入焊盘内走线，跨电阻时累加两侧铜线，排除器件内部延时。另有按焊盘等电位计算的铜连通图，两种计算同时通过才接受。直接相减两个多端网络的总铜长会计入另一方向的支线，不能用作插入路径差。
6. [补充地铜处理](file:///E:/HomeProject/free-router/free_router/pour_trim.py) 仅适用于另有内层地平面且本层无地线分支、无表贴接地点的外层地铜。调用同一 Freerouting 版本提取各个连通区域，加入 DSN 开窗，重新填充后检查只余主区且主区面积变化不超过 0.001 mm²。上表 H723 的底层地铜由 24 个区域减至 1 个，主区保持 5138.3112 mm²。RC4 无此附加覆铜。

## 规则边界

- 本轮 USB 线宽 5 mil、间距 6.3 mil。原始导出中的 10 mil 默认值由项目规则覆盖。测试按 24 / 12 mil 通孔、11.8 mil 最小孔距处理。原板缺少完整制造规则和实测叠层。中心线差、几何耦合检查和 SI 提示均不能替代阻抗、时延或实物测试。
- 准备脚本将六个机械孔的半径各加大 6.5 mil。两块板的放大模型各有 4 处原有定位孔与焊盘间距冲突。工具对照布线前后冲突类型、距离、对象及坐标，检查所有新增走线和过孔与孔边的实际间距，单独对原始孔径模型执行冻结 DRC。报告保留两种模型的数据。
- 本入口支持单个扁平顶面引脚图、一个可识别的同值同封装串联电阻组、一个保护芯片，以及同排等距的四个交错触点。晶振模式要求一个双信号晶振和两颗独立接地负载。当前拓扑的关键线都在顶层。多层差分换层、拆线和回流孔优化见[六层项目](file:///E:/HomeProject/free-router/docs/pair-exchange.md)。
- `accepted` 表示通过本任务的关键网络约束和整板几何检查。其他网络的 SI 提示保留在复核数据中。仍需在编辑器应用完整布局、导入整板铜线、重铺铜并进行原生 DRC 和制造审查。

## 本机复现

从 [free-router 根目录](file:///E:/HomeProject/free-router) 运行。每次选用新建输出目录。复核只读已有结果，`--recheck` 在另一个新目录中重新执行三次 DRC 和覆铜验证。使用支持上述接口的本机分支 JAR 及 JDK 25。

```powershell
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$env:FREEROUTING_JAVA_OPTS = '-XX:ActiveProcessorCount=1 -XX:+UseSerialGC -Xmx2g'
$jar = 'runs/usb3-hub-mini-live-20261211/verified-55-six/p4-lock-bottom-north/guided-layered.jar'
$prep = 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py'
$pcb = 'D:/HomeProject/honda-connect-3/hardware'
$out = 'runs/reversible-' + (Get-Date -Format 'yyyyMMdd-HHmmss')
python -B -m free_router route-link --work "$pcb/rc4-red-panda-aio/pcb_work" --router $jar --dsn-prep $prep --drill 12 --hole-gap 11.8 --max-move-mm 18 --clock --layouts 3 --passes 20 --out "$out/rc"
python -B -m bench.audit_link --routed "$out/rc" --recheck $jar "$out/check" --out "$out/rc.json" --view "$out/rc.html" --title 'RC4 AIO'
python -B -m free_router route-link --work "$pcb/rc4-red-panda-h723/pcb_work" --router $jar --dsn-prep $prep --drill 12 --hole-gap 11.8 --max-move-mm 44 --out "$out/h"
python -B -m free_router route-link --work "$pcb/rc4-red-panda-h723/pcb_work" --router $jar --dsn-prep $prep --drill 12 --hole-gap 11.8 --max-move-mm 44 --clock --layouts 2 --passes 14 --attempts 2 --timeout 100 --out "$out/h-clock"
python -B -m bench.audit_link --routed "$out/h-clock" --recheck $jar "$out/check-h" --out "$out/h.json" --view "$out/h.html" --title 'H723'
python -B -m unittest discover -s tests -p test_mirrored_link.py
```

`--lock-ref` 可以重复指定。预算分别控制联合搜索状态、合法布局、整板尝试次数和每次外部求解时间。输出的 `report.json` 指向已接受的尝试目录。导入时须同时使用同一候选的布局、规则、完整走线和 DSN 覆铜开窗，不能把仅含余网的 SES 应用到原布局。
