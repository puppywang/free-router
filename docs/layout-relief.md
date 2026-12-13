# 让差分对寻路器自己调整布线顺序和器件位置

下文保留最初的试验结果。[新版换层交叉及导出前检查](file:///E:/HomeProject/free-router/docs/crossover.md)在同一份 71 网样本上把 HSD3 的含孔壁长度从 42.734 mm 缩至 27.859 mm。

**[71 条缺线试验](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/audit-71h.json)全部接通。** 从 55 × 55 mm 六层 VL822 的[保存版](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/junctionverified-audit)同时删除全部 19 对点对点差分线和 33 条可重布普通信号，共 856 段线、48 个孔。[输入](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/input-71/withheld.json)保留电源、地、HSD0 分支、其余受保护布线和器件位置。原走线只在事后衡量路径变化时使用。

## 71 条缺线的复核

[搜索报告](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/route-71h/report.json)记录了四次尝试。第一轮 SSRX0 的回层位置被占用。第二轮提前安排 SSRX0，DP14 受阻。第三轮把 DP12 延后，DP5 缺少合法的地孔移动位置。第四轮再延后 DP8，让短距离出线先完成，之后重算 DP5、DP8 和 DP12。三次重试共复用 13 次已验收的线对搜索。器件原位保留。

| 检查项 | [重新读取候选铜线](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/route-71h/tracks.json) |
| --- | --- |
| 整板铜连通图 | 80 组待连接焊盘降至 0，悬空铜岛 0 |
| 差分几何 | 19 对均对称换层，最大含孔壁对内差 0.02356 mm，未耦合中段合计 0 mm |
| 跨电容通道 | 5 条 TX 全部通过，最大差 0.00102 mm |
| 回流和避空 | 25 处回流通过，最远 98.6 mil。59,878 个线孔组合的最小边缘间距为 9.399 mil |
| SSRX0 | 两根各 36.721 mm，各两枚信号孔 |
| 整板铜线 | 1,380 段线、194 个孔。HSD0 六条端点路径换层顺序保持，长度变化小于 0.000004 mm |

[第一次冻结检查](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/physical-71g/raw/physical.json)在 HSD1+ 的同一处折角报告两条孔距违规，要求 0.1537 mm，实测 0.1507 mm。成对网格寻路在紧凑过孔模式或启用参考面间距保护时，对编辑器线孔间距增加 0.25 mil 搜索余量。复算后仅 HSD1 的六段线变化，过孔完全一致。[三种冻结导入](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/physical-71h/report.json)的线距和孔距违规均为 0。原始模式仍提示 5 组未连、32 条线端和 5 个孔悬空。登记同网铜内接触后为 GND、VCC_1V、VCC_3V3 三组平面网络和 22 条线端提示，数量与保存版相同。

[显式给出通道表的复跑](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/repeat-71h/report.json)与自动推导通道的结果逐文件一致，详见[汇总](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/verification.json)。[独立复核程序](file:///E:/HomeProject/free-router/bench/audit_pair_trial.py)会核对输入输出摘要、所删铜线、器件坐标、连通性、SI 和冻结报告。原有 HSD0 分支的一处换层告警仍在。最大绕行出现在 HSD3，每根从 27.277 mm 增至 42.734 mm。普通信号的 51 条端点路径中，最大增量为 USBOC4 的 3.333 mm。结果仅供离线验证，尚未对这份候选进行原生重铺、编辑器 DRC 或电气实测。

## 69 条缺线的对照

此组保留原有 HSD1，删去 18 对差分和 33 条普通信号，共 762 段、44 孔。

| 指标 | [独立回读](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/audit-69.json) |
| --- | --- |
| 需要连接的焊盘组 | 78 组降到 0，悬空铜岛 0 |
| 重新布线的 18 对差分线 | 全部对称换层，最大含孔壁对内差 0.02356 mm，未耦合中段合计 0 mm |
| 5 条跨电容 TX 链 | 自动识别，另用独立定义复算，最大差 0.00102 mm |
| 参考面 | 25 处换层回流均满足 100 mil 以内要求，最大 98.6 mil |
| 与异网非地孔的边缘距离 | 检查 56,872 个涉及新差分线或新信号孔的线孔组合，最小 9.399 mil，设置下限 9.35 mil |
| SSRX0 | 正负线各约 36.721 mm，各两枚过孔 |
| 整板结果 | 1,410 段线、194 个孔，保留原有 HSD0 分支的一处换层告警 |

[原始搜索记录](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/route-69/report.json)给出三次尝试。最初 SSRX0 的回层通道被占用，第二轮提前安排这对线。第三轮将 HSD3 延后，在其他通道落定后反向搜索，转到底层再返回。HSD3 每根从保存版的 27.277 mm 增到 42.734 mm，增加 15.457 mm。DP6 从 24.900 mm 增到 26.737 mm。已删除的路径没有可用于增长检查的输入基准。原先仍连通、随后被拆除的邻线会按原长度和换层次数做回归检查。

[Freerouting 冻结导入](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/physical-69/report.json)的三种检查都没有线距或孔距违规。原始导入有 5 组未连、32 条悬空线端、5 个悬空孔。登记同网铜内接触后，剩余 GND、VCC_1V、VCC_3V3 三组平面网络提示和 22 条线端提示，与保存版同口径一致。输入中保留已有平面模型，实际避空和参考面仍要在编辑器重铺后复核。上述结果是离线几何和连通性测试，未执行在线写回、原生 DRC、阻抗或眼图实测。

## 自动移件对照

[移件样本](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/input-displaced/withheld.json)刻意把 CTX9 和 CTX10 向 Y 负方向移动 12 mil，同时移除两侧的 DP18 和 DP19。使用 16,000 次搜索预算时，[固定布局对照](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/fixed-control/report.json)在重试范围内没有解。开启布局优化后，[工具](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/auto-shift/report.json)识别出一组串联电容，将两颗一起向 Y 正方向移动 8 mil（0.2032 mm），重布两侧。完整 TX0 两腿各约 23.67042 mm。该测试专用的原生文档由本地快照合成，生成的补丁只用于验证坐标和对象绑定。

在同一偏移基础上再删去 33 条普通信号，[37 条缺线测试](file:///E:/HomeProject/free-router/runs/vl822-layout-20261212/audit-37.json)同样通过。两次导出的板图、走线和 DSN 逐文件相同。最终 Y 为 1702.4 mil，原保存版为 1706.4 mil。这个偏移属于测试输入。69 条测试保持器件原位。

## 工具处理顺序

1. [联合拆线调度](file:///E:/HomeProject/free-router/free_router/route_pairs.py)根据阻挡次数释放可重布的邻线，保留成功的顺序，将抢占通道的线对延后。关闭路径回退时，同一次固定布局搜索可复用已通过的前缀。移动器件或改变拆线集合后重新求解。
2. [双线搜索](file:///E:/HomeProject/free-router/free_router/coupled_maze.py)将方向、极性、铜层、换层次数和可移动障碍放入状态。从连接器反向出发时将网格原点保留在细间距芯片。宽间距串联焊盘可以从侧边斜向引出。[成对过孔转角](file:///E:/HomeProject/free-router/free_router/elbow_channel.py)按焊盘几何规划交错孔位。[长度补偿](file:///E:/HomeProject/free-router/free_router/joint.py)最多在三段直线上分配原有的补偿量，优先减小分层长度差。
3. [布局重试](file:///E:/HomeProject/free-router/free_router/layout_relief.py)只平移同面、同一通道的两颗两脚贴片 R 或 C，保持旋转和相对位置。检查封装外形、板边、禁布区、邻近铜线、焊盘和孔。锁定、固定、成组、预布线和受保护对象会限制移动。新增回流孔按具体位置保护，其他可移动地孔仍需复核回流。
4. `--placement-limit` 默认最多尝试 3 个合法位移，设为 0 固定布局。`--move-radius` 默认 24 mil。`--lock-ref` 可重复指定。只有显式提供 `--native-source` 才从原生文档读取额外锁定和分组信息，并生成补丁。移动候选要同时使用输出的板图、DSN 和铜线。
5. 缺省时根据两条独立的串联阻容路径推导通道，取各段中最紧的偏差限值作为全链预算。遇到极性不清、分支或预算不全的链，检查报告中的 `inferred_channels` 并用 `--channels` 提供完整定义。显式通道表优先。

## 复现

在仓库根目录运行。示例从已保存的六层快照构造独立输入，所有输出都使用新目录。复核单独传入已知的串联链，求解阶段不读取这份链表。

```powershell
$src = 'runs/vl822-joint-20261212/junctionverified-audit'
$lib = 'runs/usb3-hub-mini-live-20261211/verified-55-six'
$root = "runs/replay-layout-$(Get-Date -Format yyyyMMdd-HHmmss)"
$env:FREEROUTING_JAVA = 'D:/HomeProject/freerouting-fork/.tools/jdk-25'
$nets = python -B -c "from free_router.control_maze import eligible; from free_router.io_easyeda import load_workdir; print(*sorted(eligible(load_workdir('$src'),())),sep=chr(10))"
python -B -m bench.withhold_pairs --work $src --out "$root/input" `
  --pairs DP1 DP2 DP3 DP4 DP5 DP6 DP7 DP8 DP9 DP10 DP11 DP12 DP13 DP14 DP15 DP16 DP17 DP18 DP19 --nets $nets
python -B -m free_router route-pairs --work "$root/input" --out "$root/routed" `
  --reference-gap 9.35 --budget 80000 --relief-limit 5 --backtracks 0 --layer-z "$lib/p4-3313-z.json"
python -B -m free_router freeze --body-contacts --work "$root/routed" --out "$root/physical" `
  --dsn-prep 'D:/HomeProject/easyeda-all-in-one-mcp/pcb-flow/dsn_prep.py' `
  --router "$lib/p4-lock-bottom-north/guided-layered.jar"
python -B -m bench.audit_pair_trial --source $src --fixture "$root/input" `
  --routed "$root/routed" --physical "$root/physical" --layer-z "$lib/p4-3313-z.json" `
  --channels runs/vl822-tool-limit-20261212/channels.json --out "$root/audit.json"
```

复现 69 条时从生成命令中去掉 DP8，去掉 `--relief-limit 5`。复现移件测试时，在新目录将样本参数改为 `--pairs DP18 DP19 --nets $nets --shift-components 0 -12 CTX9 CTX10`，使用默认的拆线重试次数。复现四网对照时再去掉 `--nets $nets`，预算改为 16000，使用默认回退次数。先用 `--placement-limit 0` 运行一次，再换输出目录恢复默认配置。
