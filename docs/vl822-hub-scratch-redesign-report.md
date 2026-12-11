# VL822 hub：从头重新布板报告（2026-12-10 ~ 12-11）

前两轮（[reroute](vl822-hub-reroute-report.md)、[power-rework](vl822-hub-power-rework-report.md)）是在原板布局上修补。这一轮按要求**从头布板**：原板只作参考，不照搬坐标、走线和丝印。外形、尺寸、连接器排布全部自由，做在同一工程里新建的 PCB 上。

## 结论

- 新板是工程 `24021a947c3c4abb87168c9975567fa9` 里的 **PCB2_1**（uuid `bbfbad6c5f95d054`，板名“输入typeC版本_1”），已保存。PCB2（final-13）没有动，仍可对比。
- 板子 90 × 53 mm，4 层，圆角 2 mm。Inner1、Inner2 两层都是整片 GND，重铺后各只有 1 个铜岛。
- 布线完整：
  - 1104 段、162 孔、总长 2018 mm，0 未布通；
  - 路由器零窄化回退：没有 5.9 mil 线，也没有细线；
  - 225/225 段预布线、109/109 个预布过孔原样保留。
- **编辑器 DRC 只剩 1 项**，就是豁免的 HSD0 整网长度差（47.7 mil）。
- USB 审计：20 对、21 组端点比较全部连通，5 路 TX 通道全过。唯一不过的是豁免的 HSD0 B 分支（见“豁免与已知限制”）。
- 布后电源审计（编辑器原生铜皮）：**FAIL 5、PASS 87、UNKNOWN 60**。
  - 5 项 FAIL 都是 3V3 去耦电容出引脚时的 8 mil 窄段，这是取舍后有意保留的。
  - route-05 时有 38 项 FAIL。
  - 60 项 UNKNOWN 里 55 项由 GND 平面审计补证为 PASS；4 项是端口大电容经 USB-A 脚 1 的 0.7 mm 金属化孔换层，人工判定可接受；1 项是 USB-C A1 的 GND 回流偏弱（CHECK，final-13 同样如此），12-11 已补线修复。详见“原生快照复核”。
- GND 平面审计：Inner1、Inner2 各 1 个外环、0 个浮岛；87 个 GND 过孔和 22 个金属化 GND 焊盘都同时接到两层平面；GND 是一个连通组（282 个节点）。
- 丝印全部是我们自己的：
  - 端口号 P1–P4、LED 编号 1–4、输入标注 `5V IN USB-C`、板名 `VL822 USB 5Gbps 4-Port Hub`、版本 `Rev A  2026-12`；
  - 70 个位号全部摆放，其中 40 个在底层丝印；
  - 独立复核：压焊盘、互相重叠、出板边都是 0。
- 已导出 `final-01/VL822-Hub-scratch-final-01.epro`（SHA-256 `a70aabc8…6dea211`）。
- 12-11 追加了 3 个 M3 安装孔（3.2 mm 非金属化，都在板子左侧，见“安装孔”）并已保存；`5V IN USB-C` 挪到了 USB-C 右侧。加孔后编辑器 DRC 仍只有 HSD0 一项，两层 GND 铺铜仍各 1 块。final-01 的 epro 是加孔前的版本。加孔、换料后的版本导出为 `final-02/VL822-Hub-scratch-final-02.epro`（SHA-256 `4c7dbb22…8b40e16b1`，987 747 字节；PCB2_1 在包内的 uuid 是 `8a070a2b…`），已核对含 H1–H3、`SHARED 5V`，以及新换的 4 颗 15k 和 4 颗 330 Ω。第一次导出失败，是因为 easyeda MCP 对编辑器标签页的调试租约（默认 600 秒）还没过期，导出脚本 `editor-task.mjs` 连不上；等 MCP 空闲超过租约时间再跑就成功了。
- 12-11 为支持 1.5 A 快充，把 CH217K 的 Rset 从 59 kΩ 改到 30.33 kΩ（RILkA 22k→15k、RILkB 22k→330 Ω，同封装、库存料），限流 1.7–2.4 A；加了丝印 `SHARED 5V`。同步后 129 个器件的位置、封装、焊盘网络、位号丝印都没变，DRC 仍只有 HSD0 一项。快充还取决于 VL822 默认固件，要打样实测（见“端口电源开关 CH217K”）。
- 12-11 修复 USB5.A1 回流偏弱：顶层加一段 10 mil GND 线，从 A1 焊盘中心 (1473.4, 338) 直连正上方的 B12 金属化 GND 脚 (1471.4, 290.4)。B12 两层平面都接，所以 A1 到平面的回流距离从约 1.3 mm 缩到 0.5 mm 以内，不用加过孔。新线离 A2（SSTX0+）焊盘角约 9.9 mil，离 B11（SSRX0+）约 15 mil。重铺铜后两层 GND 各 1 块，DRC 仍只有 HSD0 一项，已保存。导出为 `final-03/VL822-Hub-scratch-final-03.epro`（SHA-256 `d716fc90…c027512d`，987 775 字节；已核对包内含这段新线）。
- 12-11 走线转角加了圆弧（倒圆角）。
  - 先把 PCB2_1 备份为 `PCB2_1-backup-pre-arcs`（`d93e56e9ee601d55`）；
  - 共 309 段圆弧，按真实焊盘形状检查了间距，差分对用同心弧，并控制了每对的长度差；
  - DRC 仍只有 HSD0 一项，长度差从 1.211 降到 1.179 mm；连通性不变，没有一对差分线超限；
  - 导出为 `final-04/VL822-Hub-scratch-final-04.epro`（SHA-256 `57b1d1d4…ec1745c4f788`）；
  - 详见 `docs/arc-tracks-and-fillet-trial.md`。
  - 注意：`runs/` 下旧的电源审计脚本不认弧线，final-01 的原生快照审计对应的是加弧线前的铜皮。弧线没有改变线宽，只缩短了转角处的路径。
- 12-11 补了 6 个换层回流 GND 过孔（弧线保留）。分析器的 si_return_path 规则：信号过孔在两层 GND 平面之间换参考层时，100 mil 内要有 GND 过孔。原先有 6 个信号过孔不满足：
  - 用 MCP `pcb_flow_stitch` 先试算再施加，过孔 18/8 mil，只放过孔、不连焊盘；
  - 施加后几何 DRC 和连通性都是 0 新增，原有 2898 个图元没有变化；
  - 全板 DRC 仍只有 HSD0 一项（1.179 mm）；已保存。

  | 信号网络 | 信号过孔 (mil) | 原最近 GND 过孔 | 新 GND 过孔 (mil) | 新距离 |
  |---|---|---|---|---|
  | $1N5458 | (1618.3, 643.9) | 109 mil | (1684, 578) | 93 mil |
  | HSD0+ | (1572, 361.7) | 123 mil | (1556, 438) | 78 mil |
  | HSD1+ | (1968.7, 984.1) | 174 mil | (2058, 984) | 89 mil |
  | HSD1− | (1951.7, 1001.1) | 156 mil | (1952, 1092) | 91 mil |
  | HSD3− | (1685.9, 1086.1) | 101 mil | (1686, 1126) | 40 mil |
  | USS_XI | (1284.2, 836.1) | 165 mil | (1294, 862) | 28 mil |

  - $1N5458、HSD1± 周围走线太密，60 mil 内找不到合法位置，把搜索半径放宽到 95 mil 才放下，最后在 78–93 mil，满足 100 mil 的要求但余量不大。
  - 复核：用同一份板子数据分别带和不带这 6 个过孔跑分析器。区别只有 6 条 si_return_path 消失（换层无回流 6/13 → 0/13），没有新增问题，走线长度、差分长度差不变。
  - 导出为 `final-05/VL822-Hub-scratch-final-05.epro`（SHA-256 `92d14bb3…a0f0b12e`，1 076 735 字节）。已核对包内 PCB2_1 有 168 个过孔，含这 6 个新过孔，弧线仍是 309 段；PCB1、PCB2、PCB1_1 和 final-04 一致。比 final-04 小，是因为试验副本 1 已删除。
  - 运行目录 `runs/usb3-hub-scratch-20261210/return-vias/`（`floorplan.json` 的 `stitch` 段、试算计划 `work/backups/2026-12-11T08-05-43-840Z-c95c0d8a/stitch-plan.json`、事务记录 `work/stitch-transactions/0bc9931f-….json`）。

## 布局（我们自己的拓扑）

布局从 VL822 的引脚分面出发，没有参考原板坐标。脚本是 `design/place.py`，输出 `placement.json`。

- **端口**：4 个 USB-A 排在上边沿，间距 20 mm，端口 1 在最右。U1 旋转 −135°，引脚分面和端口对应：
  - L 面 → 端口 1、2；
  - B 面 → 端口 3、4；
  - R 面 → 上行口；
  - T 面 → LED 和配置脚。
- **上行**：USB-C（USB5）放在下边沿，位于 U1 的 R 面正下方。HSD0 和 SSRX0/SSTX0 直接从 R 面下来。
- **端口电源**：每个口的电源开关（PSW、CIPS/CPSW、REN、RIL）放在底层，位于 USB-A 前端下方。大电容放在连接器后面的顶层，并且放在避开本口 SS 走线的那一侧。
- **两路降压（TX4113）**：放在右下角 T 面一侧，这一侧没有 SuperSpeed。VIN 小电容、自举电容、电感、输出电容、FB 分压都紧贴芯片。
- **U1 供电**：
  - VCC_1V 每个引脚经一个“内圈过孔”下到底层。内圈过孔在 EP 和焊盘圈之间，r = 144.3 mil。
  - 底层有一圈 60 mil 的 1V 环，8 颗去耦电容放在芯片正下方，4 颗放在对角。
  - VCC_3V3 引脚向外出线到各自的电容。
- **状态 LED**：竖排在右边沿，LEDk 由 U1 的 LEDk 脚驱动，对应端口 k。
- 离线检查 `design/check.py`：焊盘间距、本体重叠、板边距离全部为 0 问题。

## 预布线（`design/build_prewires.py` → `prewires.json`，以 protect 方式锁定）

| 区 | 内容 |
|---|---|
| A U1 核心 | 1V 引脚 → 内圈过孔（7 mil，30.9 mil 长）；EP 3×3 GND 过孔；底层 1V 环；电容和内圈过孔到环中心线的 20 mil 辐条；对角电容；COP1 输出板 → 4 孔过孔组 → 1V 主干进环 |
| B 降压 | VIN 岛和 VIN 过孔对；PW.5→CBP、PW.6→L、CBST.SW→PW.6 都走直线；FB 两支从 PW.3 直接出发；电感到 COPA、COPB 各一根 50 mil 直线；Kelvin 取样从输出电容取 |
| C 5V | USB-C VBUS：A4↔B9、A9↔B4 互连；B 脚 20 mil 只走出引脚的 25 mil，之后 36 mil；底层母排 → 70 mil 主干 → 右边沿 80 mil → 上边沿母线 → 每口下拉到 CIPS/CPSW/PSW.VIN |
| D 端口 VOUT | PSW.VOUT 走底层直到 USB 脚 1 和 C2k；顶层一条带从脚 1 接到大电容 |
| E GND 回流 | 所有小 GND 焊盘旁边各放一个固定过孔（自动找位，间距 ≥ 8 mil），**不再有路由器放的盘中孔**；大电容 GND 在焊盘轴线上放一个孔、两侧各一个 |
| F 3V3 去耦 | U1 的 5 个 VCC_3V3 引脚各自走到对应电容（CV13–17），2.2–2.6 mm；路径避开 route-05 已知可行的高速出线走廊 |

## 迭代过程

| 轮次 | 变化 | 结果 |
|---|---|---|
| route-03 | v2 预布线（环辐条），种子 7 | 首次导入；电源审计未跑 |
| route-04/05 | v3/v4：给小 GND 焊盘加固定回流过孔 | 盘中孔清零；**电源审计 38 项 FAIL** |
| route-06 | v5：降压直线化、VBUS 加宽、3V3 去耦直连等；CBP1/2 向 PW.5 移 7 mil | 3V3 过孔堵住了 HSD2/HSD3/SSRX2 的扇出，1 处未布通 |
| route-07 | v5b：3V3 去耦路径避让已知高速走廊 | FAIL 降到 12；但种子 7 出现窄化回退 |
| route-08 | v5c：大电容 GND 孔放到轴线上；内圈辐条 18 → 20 mil | 无窄化，但 HSD3 两根线的换层数不一致 |
| explore-08 | route-08 DSN 上远端扫 24 个种子 | 只有种子 16 全部过检 |
| **route-09** | 本地用种子 16 重跑（SES 与远端逐字节一致）后导入 | **当前版本** |

扫种子用 `rank_sweep.py`，标准和 `audit_run.py` 一样。出现以下任何一项就淘汰：预布线丢失、5.906 mil 窄化、细线、未布通、除 HSD0-B 外的 USB 不过。

## 审计结果（route-09）

USB（`route-09/usb-layered-audit.json`）：

| 端口 | usb2 偏差 / 预算 | SS RX 偏差 | TX（电容前 / 后） |
|---|---|---|---|
| USB0 上行 | A 0.261 / 1.27 mm；B 见豁免 | 0.113 / 0.127 | 0.002 / 0.032 |
| USB1 | 0.110 / 0.254 | 0.035 | 0.000 / 0.002 |
| USB2 | 0.050 / 0.254 | 0.001 | 0.042 / 0.002 |
| USB3 | 0.000 / 0.254 | 0.048 | 0.001 / 0.002 |
| USB4 | 0.002 / 0.254 | 0.113 | 0.059 / 0.002 |

布后电源审计（`postroute_power_audit.py --copper-source ses`）：

- 配置：`audit-config/power-audit-config-scratch.json`。门限和 final-13 相同。去耦电容对应的引脚改用本板自己的分配（就近同网 U1 脚），原映射保留在 `cv_mapping_final13`。
- 降压各项都 PASS（route-05 时 SW、BOOT、FB、OUT_B 等 9 项是 FAIL）：
  - SW 3.02 mm（门限 ≤ 3.3）；
  - BOOT_SW 1.75 mm；
  - FB 2.05 / 2.3 mm；
  - 电感到两颗输出电容 2.5 mm、50 mil。
- 端口 ISET、EN 全部 PASS；1V 去耦 CV1–12 全部 PASS。
- 5 项 FAIL：CV13–17 出引脚的 8 mil 段连续 1.2–2.2 mm，超过 0.8 mm 的窄段上限。原因见下一节。
- 86 项 UNKNOWN 分三类：
  - 55 项是 GND 平面回流证据，铺铜不在 SES 里；
  - VBUS 链经过 THT 脚（USB-A 脚 1、USB-C B4/B9），只凭 SES 无法证明孔壁导通；
  - 电流分配、镀层、温度等需要实测的假设。

  这些在 final-01 上用编辑器原生快照复核，见下一节。

其他检查：
- GND 回流：所有被检小焊盘都有 ≤ 61 mil 的回流过孔，没有盘中孔。大电容 GND 焊盘中心到过孔 86 mil：焊盘本身 3.5 mm 长，孔离焊盘边 8 mil。
- 铺铜：两层 GND 重铺后各 1 个铜岛。

## 原生快照复核（final-01）

保存后的 PCB2_1 抓了一份编辑器原生快照（`final-01/native/native-snapshot.json`，SHA-256 `815ada69f3e5a276…`），用它重跑电源审计和 GND 平面审计。

抓取脚本：
- `audit-config/build_native_capture.py --document-uuid bbfbad6c5f95d054 --plan-output … --snapshot-output …`。文档 uuid 改成参数，不再写死 PCB2。
- 模板 `audit-config/native-capture.template.js` 只改了一处：编辑器源码最后一条记录（POURED）末尾没有 `|`，原模板会报 “Unsupported native source record”。现在只对最后一行放宽这个要求。
- 器件封装几何沿用 PCB2 的缓存（同一批封装）。

电源审计（`final-01/power-audit-native/`，`--copper-source native`）：
- 1104 条原生走线全部参与，162 个过孔全部和原生过孔对上，没有缺钻孔或孔径不符。
- 结果 **FAIL 5、PASS 87、UNKNOWN 60**。和 SES 模式相比，26 项从 UNKNOWN 变成 PASS，没有任何一项变差：
  - 两路降压的 EN、VIN 大电容和 VIN 高频电容；
  - 每个端口的 VIN 馈电、VIN 大电容、VIN 高频电容、VBUS 到连接器、VBUS 输出高频电容。
  - 其中 `PORTk_VIN_*` 在 SES 模式下受“共线点合并”影响（见豁免第 4 条），原生走线没有这个问题。
- 5 项 FAIL 不变：CV13–17 出引脚 8 mil 段连续 2.20 / 1.89 / 1.19 / 1.24 / 1.30 mm。

GND 平面审计（`final-01/gnd-plane-audit/`）：
- Inner1、Inner2 各 1 个外环、95 个孔、4468.7 mm²、0 个浮岛。
- 87 个 GND 过孔、22 个金属化 GND 焊盘都同时接到两层平面；没有非 GND 过孔或焊盘碰到平面；GND 只有一个连通组，没有脱离的部分。
- 高速网参考平面：40 个网都检查了。扣除本网换层孔自身的反焊盘后，剩余空洞每网 ≤ 7.1 mil，全部位于本网换层点（final-13 最大 7.4 mil）。没有跨平面分割。
- 和电源审计合并（`power-unknown-vs-plane.md`）：55 项 `GND_NEAR_*` 由平面证据补为 PASS（有效过孔同时接 L15 + L16）。

剩下 5 项的判断：
- `PORT1–4_VBUS_OUT_BULK`（4 项）：PSW.1 → 顶层 30 mil → USB-A 脚 1 → 底层 30 mil → 大电容，共 26 mm。换层靠的是连接器脚 1 的金属化孔：孔 0.7 mm（27.56 mil）、焊盘 1.3 mm。审计规则不会自动把连接器孔当成“两个并联专用过孔”，所以报 UNKNOWN。一个 0.7 mm 孔壁的载流能力高于两个 0.3 mm 过孔，单口 0.9–1.5 A 没有问题，**人工判定通过**。
- `GND_PLANE_THERMAL_PORT_RETURN`（CHECK，USB5.A1 偏弱）：A1 是 USB-C 顶层 SMD GND 脚，经 10 mil 走线约 1.5 mm 到一个 GND 过孔，过孔离焊盘中心 1.27 mm，刚超过审计的 1 mm 统计半径。输入地电流主要走 B1、B12 两个金属化脚和外壳脚，这两个都接两层平面。final-13 也是同样的 CHECK。可接受；要消掉的话，把 A1 的回流过孔挪到 1 mm 以内。**12-11 已修复**：顶层加 10 mil 线把 A1 直连 B12（金属化 GND 脚，距 A1 焊盘下沿约 0.47 mm），见“结论”。

## 豁免与已知限制

1. **HSD0 B 分支（用户批准的豁免）**：
   - Type-C 正反插的 D+/D− 交叉只用 1 个过孔完成：HSD0+ 经底层到 B6，HSD0− 在顶层直接把 A7 连到 B7。
   - 审计按“每过一次孔记 1.6 mm”计算，得到 3.459 mm；平面长度差只有 0.26 mm。
   - 编辑器整网长度差 47.7 mil 也来自这里。
   - 要在门限内做到两根线换层数相同，得多打几个孔或绕长路，代价更大。因此本板去掉了 `route_validation` 门（原策略存档在 `route/route-validation-policy-removed.json`，审计时仍按完整策略检查并报出）。
2. **3V3 去耦电容出线 8 mil**：
   - 0.4 mm 引脚间距下，相邻脚（HSD2±、HSD3±、SSRX2±、SSTX3 电容网等）的出线和它平行走 1–2 mm。20 mil 线放不下，过孔也只能放在这段之后。
   - 路径从 route-05 的 5.6–10.2 mm（路由器自己走的树形）缩短到 2.2–2.6 mm，过孔后底层 20 mil。
   - VCC_3V3 网络规则保持 8 mil，原因同上。
3. **SSRX1 出脚 5 mil**：联合布线在焊盘处出线用 0.127 mm，0.8 mm 内回到 9.5 mil。final-13 也是这样，已接受。
4. **CPSW“未布通”是审计假象**：
   - SES 会合并共线点，CIPS.1–CPSW.1 的 30 mil 线穿过 CPSW.1 焊盘中部时，审计看不到端点。
   - 铜实际压在焊盘上，编辑器 DRC 也没有未连接报告。原生快照审计里 `PORTk_VIN_*` 全部 PASS，证实了这一点。
5. **LED2 一段 0.4 mil 手工微调**：
   - 编辑器把坐标取整到 0.1 mil，使 LED2 斜段离 U1.71–73 的焊盘尖只剩 5.9 mil（规则 6 mil）。
   - 已把这段沿两侧的直线段平移 0.42 mil，DRC 归零。
   - 这一处和 SES 有 < 1 mil 的差异。
6. **LED 对应关系（已对照规格书，2026-12-11）**：LED k 对应 Pk，网名、电路和丝印三者一致。依据是 VL822 规格书 Table 1（VL822-Q7，即 QFN-76，和本板 U1 `VL822-QFN76` 一致）和 Pin Descriptions。
   - 规格书：69–72 脚是 USBLED1–4，“DFPk LED Indicator，Active High Output for LED Use”。
   - 本板 LED 链：U1.69–72 → 网 LED1–4 → RLk → LEDk 阳极，阴极接 GND。这是高电平点亮，和规格书一致。
   - 同一个 DFPk 的其余引脚都落在 USBk 上：

     | k | HSDk± | SSRXk± | SSTXk±（经 CTX 电容） | USBPEk → QPEk → PSWk | USBOCk ← PSWk.3 | VBUS_Pk | 丝印 |
     |---|---|---|---|---|---|---|---|
     | 1 | 9/10 → USB1 | 6/7 → USB1 | 3/4 → CTX1/2 → USB1 | 2 → PSW1 | 1 | PSW1.1 → USB1.1 | P1 |
     | 2 | 18/19 → USB2 | 15/16 → USB2 | 12/13 → CTX3/4 → USB2 | 76 → PSW2 | 75 | PSW2.1 → USB2.1 | P2 |
     | 3 | 22/23 → USB3 | 28/29 → USB3 | 25/26 → CTX5/6 → USB3 | 21 → PSW3 | 20 | PSW3.1 → USB3.1 | P3 |
     | 4 | 37/38 → USB4 | 34/35 → USB4 | 31/32 → CTX7/8 → USB4 | 39 → PSW4 | 40 | PSW4.1 → USB4.1 | P4 |

   - 丝印：P1–P4 分别在 USB1–4 正下方（x 与连接器中心一致）；数字 1–4 分别和 LED1–4 同行。LED1 在最靠近 P1 的那一端，四颗 LED 的顺序和端口顺序一致。
   - LED 极性已对照规格书（冲天 CT-1608UWC-P4，C52676007，`runs/usb3-hub-20261209/datasheets/CT1608_LED.pdf` 第 3 页外形图）：脚 1 为“−”（阴极），脚 2 为“+”（阳极）。板上 RLk → LEDk.2、LEDk.1 → GND，方向正确。前提是封装的焊盘编号和规格书一致（封装来自 LCSC 同料号）。
7. **安装孔只在左侧**：右侧两个角放不下，所以只做了左侧 3 个（见“安装孔”）。右侧 2/3 没有固定点，插拔 USB1/USB2 时要靠外壳开孔托住连接器。
8. **`pcb_flow_stitch` 当时不能用**：报“需要一个明确支持的闭合板框”，GND 缝合改用预布线 E 区的固定过孔代替。
   - 原因起初以为是圆角，后来查清不是：本板板框是第 11 层上的闭合折线，编辑器把它的类型记成 `NORMAL`，而 stitch 只认 `BOARD_OUTLINE`。PCB2 的圆角板框是 `BOARD_OUTLINE`，所以能用。MCP 的 `pcb_setup_board` 画出来的板框也是 `NORMAL`，同样会被拒。
   - 已在 MCP 修正（见待办第 2 条）。

## 丝印

- **自有字串**（`silk/plan_labels.py` 找空位，`pcb_PrimitiveString.create`，图层 3，居中对齐）：
  - 端口号 P1–P4 在 USB-A 下方；
  - LED 编号 1–4 在每颗 LED 的同一行；LED1 那一行有大电容的 GND 孔，所以编号左移了 60 mil；
  - `5V IN USB-C` 原在 USB-C 左侧，加安装孔 H3 后移到 USB-C 右侧 (2000, 156) mil，新位置的框不碰焊盘、过孔和顶层本体；
  - 板名和版本在左下。
- **位号**：MCP 的 `pcb_flow_silk` 在这块板上有两个问题，所以位号是用本地修正版 `silk/silk_placer_local.py` 摆的，再用 `eda_call` 应用：
  1. 它假设编辑器原点在板中心。DSN 焊盘被减去板框中心，板边界按 ±half 判断。本板原点在左下角，结果右半边的位号全部判为失败，焊盘对照也错位。
  2. 它把所有位号都当成顶层丝印。底面器件的位号在底层丝印上、镜像、锚点在右下角，需要用底层焊盘、底面本体和 maxX 锚点。

  这两处修正已合回 MCP（见待办第 2 条）。
- 复核：`silk/verify_silk.py` 用实际包围盒对照本板焊盘几何（顶、底、THT 分开），81 个标签全部 0 问题。
- 截图（编辑器视口，整板）：`final-01/img/scratch-final-full.png`、`scratch-final-no-top-silk.png`、`scratch-final-bottom.png`。

## 安装孔（12-11 追加）

先用 final-01 原生快照对整板扫了一遍（10 mil 网格）。条件：
- 孔中心离板边 ≥ 3.5 mm；
- 顶、底层铜（线、过孔、焊盘）离孔中心 ≥ 3.5 mm（M3 螺丝头 5.5 mm 加余量）；
- 两面器件本体离孔中心 ≥ 3.2 mm（铜柱或螺丝头两面都要让开）。

满足条件的点全部在 x < 31 mm 的区域。右侧两个角连 M2 都放不下：
- 右下角：底层 VBUS_5V 主干（底边 35 mil、右边沿 40 mil），以及 PW2 的反馈电阻 RMAIN_T2–T4；
- 右上角：同一条主干转向上边沿母线的拐角；USB1 外壳到右板边只有 6.9 mm。

腾出右侧位置要改 VBUS 主干的预布线并重新布线。按你的选择，这一版只做左侧：

| 孔 | 中心 (mil) | 中心 (mm) | 到最近的铜 | 到最近的本体 |
|---|---|---|---|---|
| H1 左下角 | (157.48, 157.48) | (4.0, 4.0) | 784 mil | 875 mil |
| H2 左上角 | (141.73, 1929.13) | (3.6, 49.0) | 约 219 mil（VBUS_P4 顶层线） | 约 130 mil（USB4 外壳） |
| H3 底边 | (1181.1, 157.48) | (30.0, 4.0) | 约 200 mil（SSRX0− 顶层线） | 约 205 mil（USB5） |

- 实现：自由焊盘，多层，孔和焊盘都是 3.2 mm（125.98 mil），`metallization: false`，即非金属化孔，不接网络。用 `pcb_PrimitivePad.create` 创建，焊盘号 H1–H3。
- 之后重铺铜：两层 GND 仍各 1 块。编辑器 DRC 和加孔前相同，只剩 HSD0 一项。
- H2 离 USB4 外壳的余量最小：要求 125 mil，实际约 130 mil。
- 外层没有铺铜，所以不用另加禁铜区。以后如果重新布线，要把这三个孔当作障碍。

## 端口电源开关 CH217K（对照手册）

手册：WCH《CH217 手册》V1.3，存档在 `runs/usb3-hub-20261209/datasheets/CH217DS1.pdf`。

**来历**：PSW1–4 是 12-09 换库存料那一轮加进原理图的，这次布板沿用了那份原理图。原板（`runs/usb3-hub-20261209/before/pcb-source.txt`）的情况：
- USB1–4 的 VBUS（脚 1）和 C1/C3/C5/C7（100 µF）直接挂在 VBUS_5V 上；
- VL822 的 USBPE1–4（脚 2、76、21、39）悬空；
- USBOC1–4（脚 1、75、20、40）只经 RUP5–8 上拉到 3V3。

所以原板既不能关断端口，也不能上报过流；任一下游口短路，都会直接拉低给 TX4113 供电的 VBUS_5V。

**接法与手册对照**

| 项 | 本板 | 手册 | 结论 |
|---|---|---|---|
| 引脚 | 1 VOUT→VBUS_Pk，2 GND，3 FLAG#→USBOCk，4 EN#，5 ISET，6 VIN←VBUS_5V | CH217A/K 同此 | 一致 |
| 使能 | USBPEk → QPEk（AO3400）拉低 EN#；REN 把 EN# 上拉到 5 V，所以默认关断 | EN# 低有效、高电平关机；EN# 引脚耐压 6 V | 一致 |
| 过流上报 | FLAG# 开漏，RUP 4.7k 上拉到 3V3 | 开漏，低有效；故障后 4–11 ms 才输出（去抖） | 一致 |
| 限流 | 现在 Rset = RILkA + B + C = 15k + 330 Ω + 15k = 30.33 kΩ（原为 22k + 22k + 15k = 59 kΩ） | Iset = 60K / Rset，Rset ≥ 22K，CH217K 适用 400 mA–2.7 A；Rset = 30K 时 1.7 / 2.0 / 2.4 A | 现在典型约 **1.98 A**，最小约 1.7 A（原 59 kΩ 时约 1.02 A） |
| 输入电容 | CIPSk 22 µF + CPSWk 100 nF | 建议 ≥ 10 µF | 满足 |
| 输出电容 | Ck 100 µF + 100 nF | 应用图 120 µF（参考 USB 规范），非 USB 应用可低到 10 µF | 略低于应用图；12-11 决定保留 100 µF |
| 保护 | — | 短路恒流约为 Iset 的 40–65%；过温 145 °C 关断，K 型降到 130 °C 后自动恢复；关断时 VOUT 有放电管 | — |

**限流点的容差**：手册只给了 Rset = 30K 时 Iset 为 1.7 / 2.0 / 2.4 A（最小 / 典型 / 最大），即 −15% / +20%。按同一比例推到 59 kΩ，约为 0.86–1.22 A。最小值 0.86 A 略低于 USB 3.x 每口 900 mA 的额定值；这是按比例推算的，手册没有直接给出这个阻值下的容差。

**改为支持 1.5 A 快充（12-11）**

- 目标是每口保证 1.5 A（BC1.2 CDP）。Rset 取 30 kΩ 附近，因为手册正好在 30K 给出了容差：1.7 / 2.0 / 2.4 A。
- 用库存料凑：RILkA 22k → 15k（FRC0603F1502TS，C2906995），RILkB 22k → 330 Ω（RS-03K331JT，C22104），RILkC 保持 15k。合计 30.33 kΩ，比 30K 大约 1%，限流点相应低约 1%（典型约 1.98 A，最小约 1.68 A），仍高于 1.5 A。两种料库存各 100 颗。
- 发热：1.5 A 持续时功耗 0.16–0.25 W，温升约 35–54 °C（热阻 220 °C/W）。限流点最大 2.4 A 高于 USB-A 座 1.8 A 的额定值，但只有故障或过载时才会到这个电流。
- 改法：在 PCB2_1 自己的原理图（`USB3.1 一分四拓展坞-C_1`，P2 页）里，原位放新器件，用的是工程里已有的同一个 R0603 封装（`1d62913dfd3654cc`）。旋转改回 90°，逐对核对两只引脚的坐标和旧件一致，再删旧件，沿用原位号和 uniqueId（`USB3_STOCK_RILkA/B`）。之后 `sch_update_to_pcb`（显式 `pcbUuid = bbfbad6c5f95d054`）同步到 PCB2_1。
- 同步后核对：129 个器件中只有这 8 颗换了料号；所有器件的位置、旋转、层、封装、焊盘网络和位号丝印都和 final-01 快照一致。重铺铜后两层 GND 各 1 块，DRC 仍只有 HSD0 一项。

**快充还取决于 VL822 固件**：VL822 的 BC1.2（SDP/CDP/DCP）和 Apple 等厂商模式都是“通过固件按端口配置”。本板没有 SPI Flash，脚 69–72 用作 LED，只能跑内部默认固件，而公开手册没写默认固件是否开启快充。按你的决定，这一版不加 Flash，打样后用手机加 USB 电流表实测：如果只能拿到 0.5/0.9 A，下一版就要加 SPI Flash（和 LED 共用脚 69–72），并向 VIA Labs 或代理商要固件和配置工具。库存里有 HG25Q128（SOP-8 208mil，3 颗），VL822 能否从它启动还没核实。

**总电流受输入限制**：所有 5 V 都来自上游 USB-C（无 PD，最多 5 V/3 A，主机常见只给 1.5–3 A）。按你的决定接受共享上限，所以同一时间大约只能有一个口快充；超载时 VBUS_5V 会被拉低，TX4113 供的 3V3/1V 也会跟着掉电，整个 hub 复位。丝印在 `5V IN USB-C` 下方加了 `SHARED 5V`（35 mil，(2000, 105) mil）。

## 文件与复现（运行目录 `runs/usb3-hub-scratch-20261210/`）

- 布局：`design/place.py` → `placement.json`（上一版 `placement-v1.json`）；检查：`design/check.py --wires prewires.json`
- 预布线：`design/build_prewires.py` → `prewires.json`；各版本 `route/prewires-v1 … v5c.json`
- 布线：
  - `route-09/plan.json`（种子 16）；
  - 任务 `route/work/backups/2026-12-10T15-56-26-381Z-670f0cdc/route-job.json`（SHA-256 `0071dc91…600666848`）；
  - 导入 `route-09/plan-import.json`。
- 扫种子：`explore-08/jobs.json`、`rank.json`；脚本 `rank_sweep.py`
- 审计：
  - `audit_run.py route-09`；
  - `route-09/power-audit/`；
  - `route-09/gnd-return.json`；
  - `audit-config/power-audit-config-scratch.json`。
- DRC 修正：`fix/plan-fix.json`、`fix/drc-gate.json`
- 丝印：`silk/`（`labels-plan.json`、`silk_plan_local.json`、`silk-final-boxes.json`）
- 最终：`final-01/`（保存、统计、截图、epro）；`final-02/` … `final-05/`（后续修改的 epro 与导出计划）；`return-vias/`（回流过孔）
- 原生快照复核：
  - 抓取 `audit-config/build_native_capture.py`、`audit-config/native-capture.template.js` → `final-01/native/`；
  - 电源审计 `final-01/power-audit-native/`；
  - 平面审计 `final-01/gnd-plane-audit/`（含 `power-unknown-vs-plane.md`）。
- 远端（10.129.150.205）：`C:\Users\administrator\fr-offload\` 已删除；删除前确认没有 java 和探针进程。

## 待办

1. ~~抓编辑器快照，用原生铜皮重跑电源审计和 GND 平面审计~~：已完成，见“原生快照复核”。
2. ~~MCP 修正~~：已提交到 MCP worktree `D:/HomeProject/mcp-wt/usb-hub-validation` 的 `usb-hub-validation` 分支。12-11 以 `--no-ff` 合进 MCP main（合并提交 `a74b9e1`，无冲突，合并后单元测试 204/204），已推送到 `puppywang/easyeda-all-in-one-mcp` main。12-11 删除了已合并的 worktree（`D:/HomeProject/mcp-wt/` 下的 `usb-hub-validation`、`fr-router`）和本地分支 `usb-hub-validation`、`drc-gate`、`fr-router`；`runs/` 下引用 worktree 的 11 个本地脚本（如 `editor-task.mjs`、`build_native_capture.py`）已改指 MCP 主仓库 `D:/HomeProject/easyeda-all-in-one-mcp`。
   - `09ffb3a` silk：
     - 焊盘坐标按 floorplan 的 `dsn_offset_x/y` 换算成编辑器坐标；
     - 板边按 DSN 板框多边形判断，圆角、倒角都算对；
     - 底面器件的位号放底层丝印，只和同面本体比较，锚点在右下角；
     - 周边找不到位置时再按近邻网格找。
     - 在本板上，结果和手工复核过的本地修正版逐项一致：70/70，其中 40 个在底层，0 问题。
     - 补了“非居中 + 圆角 + 底面器件”的合成板测试，旧代码在这个测试上失败。
   - `ff2d9c7` stitch：没有 `BOARD_OUTLINE` 时，接受唯一一条闭合的第 11 层折线作为板框；有多条或不闭合时仍然拒绝。用本板 final-01 快照已能建出缝合场景。
   - 抓取模板不需要合：MCP 自己的源码解析器本来就兼容最后一行没有 `|`。出问题的模板和审计脚本都在被 git 忽略的 `runs/` 下，不在任何仓库里。
3. ~~对照 VL822 规格书确认 LEDk ↔ 下行口 k~~：已确认一致，见“豁免与已知限制”第 6 条。
4. ~~是否加安装孔~~：已加左侧 3 个 M3（见“安装孔”）。如果以后要四角固定，需要改右边沿的 VBUS 主干并重新布线。
5. 投板前人工过一遍：3V3 去耦 8 mil 段（CV13–17），以及 USB-C 区域的 HSD0 交叉。12-11 由你自己人工检查。
6. ~~CH217K 限流点~~：已改为 30.33 kΩ（1.7–2.4 A），以支持 1.5 A 快充。
7. ~~每口输出电容 100 µF 还是按手册应用图加到 120 µF~~：12-11 决定保留 100 µF。
8. 打样后实测快充：用手机加 USB 电流表测默认固件下各口能拿到的电流；拿不到 1.5 A 就在下一版加 SPI Flash 并配置固件。
9. 12-11 同步原理图时，旧版 MCP 服务（合并前启动）误打开了 PCB1 并重新保存了一次。和 final-01 epro 里的 PCB1 逐项比对过（85 个器件、311 个焊盘网络、425 个过孔、343 段走线），没有实际改动。以后合并 MCP 之后要先重连服务。
10. ~~USB5.A1 GND 回流偏弱~~：12-11 已补 A1→B12 顶层短线。
11. ~~6 个换层信号过孔缺回流 GND 过孔~~：12-11 已补 6 个 GND 过孔，见“结论”。
