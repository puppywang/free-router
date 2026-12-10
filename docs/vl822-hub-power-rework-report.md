# VL822 hub：电源预布线与重新布线报告（2026-12-10）

上一轮的布线和换料见 [vl822-hub-reroute-report.md](vl822-hub-reroute-report.md)。这一轮做了两件事：
1. 先把两路 TX4113 降压级、VBUS 主干和端口 VBUS 预布并锁定，再重新布线（full-route-09 / final-09）；
2. 再按 final-09 审计的建议微调端口布局（CPSW、RIL*A），重做预布线，重新布线（full-route-13 / final-13，**当前版本**）。

## 结论

- 共享工程（`24021a947c3c4abb87168c9975567fa9`，PCB2）当前是 final-13 的布线，已保存。流程和上一轮一样，全部走外层 MCP：
  - `pcb_flow_apply_moves` 移动器件；
  - `pcb_flow_autoroute` 生成不导入的任务；
  - 跑两个独立审计，生成验证 sidecar；
  - `pcb_flow_import_routing`；
  - 重铺铜，跑 DRC，做受管 GND 缝合，保存，导出 epro。
- 布线完整：0 未布通，20/20 对走联合布线，路由器 DRC 新增 0。USB 各项偏差和 final-09 完全相同。编辑器 DRC 只剩 HSD0 整网长度一项（23.6 mil），按豁免处理。
- **布后电源审计已知失败项：route-03 46 项 → final-09 10 项 → final-13 0 项。** 通过 96 项，未知 56 项。这一轮用的是保存后重新抓取的编辑器快照，缝合孔已计入。
- 未知项全部和 GND 平面/铺铜的证据有关（见“电源审计”）。审计不把铺铜轮廓当作连通的证据，所以这类项上一轮也是未知。投板前还需要人工看一下铺铜孤岛和热焊盘。

## 端口布局微调（full-route-13）

final-09 剩下的 8 项端口失败（4 个 VIN_HF、4 个 ISET）都是布局问题，所以这一轮先动布局，再重布。

| 器件 | 移动 |
|---|---|
| CPSW1–4 | 放到 CIPSn 右侧 57.2 mil（约 1.45 mm），同一行、同一方向，不再隔着 CIPS 离 PSW.6 |
| RIL1A–4A | 向 PSW.5 方向移 20 mil（约 0.51 mm） |

移动前先离线核对焊盘间距（`power-rework/plan_moves.py`），再用 `pcb_flow_apply_moves` 应用（full-route-11）。移动会清掉走线、过孔和铺铜，所以接下来重做全部预布线，再重新布线。

预布线相对 v6 的变化：
- 加了 CIPS.1–CPSW.1 的 20 mil 直连（高频去耦）；
- 加了 PSW.5–RIL*A.1 的 5 mil ISET 线（v9 起）：先竖直、再 45°，在焊盘下方 20 mil 处转成竖直进焊盘。第一版的斜线会擦到 RIL*A.2 的焊盘角，所以改成了这个走法；
- CPSW1–4.2 各加一个 GND 过孔。

| 版本 | 问题 | 处理 |
|---|---|---|
| v8 | VIN_HF 4 项和 CV7 都通过了；不含缝合孔时剩 4 项：PORT2/3_ISET（ISET 交给路由器，绕远了）、GND_NEAR_CV1.1、GND_NEAR_CV17.1 | v9 预布 ISET 线，给 CV17.1 加 GND 过孔 |
| v9 | 给 CV17.1 加的 GND 过孔离 $1N5455 只有 1.4 mil，**$1N5458/$1N5455 联合布线 8 个种子全部失败** | v10 去掉这个过孔 |
| v10 | 种子 4：0 未布通；不含缝合孔时剩 2 项（CV1.1、CV17.1 附近没有 GND 过孔） | 选作最终版；这两个孔交给布线后的 GND 缝合 |

教训和 v3 的 CV1.1 一样：**差分对出线走廊上不能预放 GND 过孔。** 这类回流过孔应该等布线完成后，由缝合器在空位上补。

## 最终结果（full-route-13 / final-13）

| 项目 | 结果 |
|---|---|
| 预布线 | v10：151 段、78 个过孔；布线后 296/296 段原样保留 |
| 布线任务 | full-route-13，种子 4，单核 139.5 s，0 未布通，203 个过孔 |
| 联合布线 | 20/20 对 |
| 路由器物理 DRC | 与输入基线相同（4 个 NPTH 外扩），新增 0 |
| SS 段偏差（预算 0.127 mm） | 最大 0.092 mm |
| TX 通道（预算 0.127 mm） | 0.083 / 0.049 / 0.116 / 0.004 / 0.074 mm |
| USB2（预算 0.254 mm） | 最大 0.109 mm |
| HSD0 分叉（预算 1.27 mm） | A 0.596 mm，B 0.606 mm；每条腿 2 次换层 |
| 独立审计 | USB 分层审计全部通过；布线审计 0 未布通、0 悬空。唯一不通过的仍是已知的 `all_pair_total_via_counts_equal` |
| 编辑器导入 | 写入 1345 段 / 203 孔；清除校验 residual 0；新增违规 0 |
| 铺铜 | GND L15/L16 重建并填充 |
| GND 缝合 | 7 孔 + 8 段（含 CV1、CV17 附近的孔）；缝合前后几何 DRC 0、连接错误 0 |
| 编辑器 DRC | 1 项（HSD0 整网长度 23.6 mil，豁免） |
| 保存 / 导出 | 已保存，1353 段、210 孔、总长 2452.6 mm；epro 已导出 |

## 电源审计

final-13 的审计用保存后重新抓取的编辑器快照（`--native`），缝合孔已计入。前两列只在 SES 上跑，不含缝合孔。

| | route-03 | final-09（SES） | final-13（快照） |
|---|---:|---:|---:|
| 已知失败 | 46 | 10 | **0** |
| 通过 | 65 | 87 | 96 |
| 未知 | — | 55 | 56 |

上一轮剩下的几项：

| 检查 | final-09 | final-13 | 上限 |
|---|---|---|---|
| PORT1–4_VIN_HF | 6.23–8.7 mm | 2.72 mm | 5.5 mm |
| PORT1–4_ISET | 6.22 mm | 5.71 mm | 6.0 mm |
| DECAP_CV7 | 8.74 mm，3 孔 | 2.93 mm | 4.5 mm |
| DECAP_CV4 | — | 2.68 mm | — |
| GND_NEAR_CV1.1 / CV17.1 | 0.64 mm（CV1.1） | 局部铜皮通过：边距 0.19 / 0.18 mm，连线 0.23 / 0.21 mm | 0.5 mm |

56 项未知的分布：
- 51 项 GND_NEAR 的局部铜皮已经通过，只差“铺铜回填后的孤岛和热焊盘连通”这一条证据；
- 4 项附近没有可证明的同层 GND 过孔；
- 1 项是端口 GND 平面回流和热焊盘检查。

## 做法

1. **预布线进 DSN。** MCP 的 `dsn_prep.py` 支持 floorplan 里的 `prewires`，写成 `(type protect)` 的 wiring：路由器不拆、不推，并原样写回 SES。写入前会校验网络、层、过孔 padstack、线宽和坐标。
2. **预布线自查**（运行目录下的脚本，不进 Git）：
   - `check_prewires.py`：查对焊盘、对其他预布线、对板边的间距，以及连通性；
   - `check_guides.py`：查对路由器引脚逃逸引导和端点引导的间距。这项是后来加的：路由器对挡住引导过孔的情况会直接报错终止；
   - `add_gnd_vias.py`：自动给 GND 焊盘找就近过孔位置，可以指定禁布走廊；
   - `verify_prewires_in_ses.py`：布线后逐段核对预布线是否原样保留。
3. **探索放到远端打包机上跑**（10.129.150.205）：
   - 每批最多 8 个单线程 Java，每个都有超时；
   - 文件只放在 `C:\Users\administrator\fr-offload\`；
   - 结束后按 PID 回收进程，删除目录；
   - 一共跑了 13 批、约 90 次布线。
4. **最终任务在本地 MCP 上重跑**：同一个 DSN（SHA 一致），同样的参数，种子 3。本地输出与远端逐段一致：561 段、202 个过孔。

## 预布线内容（full-route-09 的 v6）

| 部分 | 内容 |
|---|---|
| 两路 TX4113 | VIN 岛（20/24/30 mil）、CIP 两孔并联、SW 到电感（20 mil）、BOOT（10 mil）、输出 40 mil 到 30 mil 汇流条；PW、CIP、CBP、COPA/B 的 GND 过孔 |
| VBUS 主干 | USB5 输入（30 mil 环）→ 底层 40 mil 上行 → y = −713.5 的 30 mil 端口母线；每个端口 PSW.6、CIPS.1 引下并互连（30 mil） |
| 端口 VBUS_Pn | PSW.1 引出 24 mil → 两孔并联 → 顶层 30 mil 到 USB.1 和大电容；C(2n−1)、C(2n) 的 GND 过孔 |
| 降压级输入 | A9 顶层逃逸 → 两孔并联 → 底层南侧干线 → 各降压级上行 |
| U1 去耦 | CV13–17（3V3）和 CV4（1V）：5 mil 引脚逃逸 + 过孔 + 20 mil 底层到电容；对应的 6 条路由器引脚逃逸引导去掉 |
| GND 过孔 | CV3、6、11、CIPS3、RIL3C、RIL4C 各一个就近过孔，U1 散热焊盘 4 个 |
| 固定的信号线 | LED1–4、USBOC1/2、$1N6379：直接用 v2 结果里布通的走法（见下） |

合计 139 段走线、74 个过孔。布线后 268/268 段、74/74 个过孔原样保留。

## v1–v7 迭代中发现的问题

| 版本 | 问题 | 处理 |
|---|---|---|
| v1 | VIN_FEED、VBUS_CONNECTOR 欠宽：PSW.6–CIPS.1 连线 20 mil，PSW.1 引出 18 mil | v2 改成 30 / 24 mil |
| v2 | 去耦和回流还有 21 项失败 | v3 加 U1 去耦、GND 过孔、散热焊盘过孔 |
| v3 | CV17 的 20 mil 底层线挡住了 VCC_1V 的引导过孔，路由器启动即报错 | 改 CV17 走法；加 `check_guides.py` |
| v3 | **HSD0 联合布线 16/16 次全部失败**：CV1.1 的 GND 过孔正好落在 HSD0 从 U1 引出的斜向走廊上 | 去掉这个过孔，放置器加禁布走廊。CV1.1 在走廊外没有合法位置 |
| v5 | HSD0 恢复（24/24 次都走联合布线），但 24 个组合里没有一个完全布通：LED/USBOC 要跨端口母线，U1 东侧太挤 | v6 把这几条网络在 v2 里布通的走法直接固定 |
| v6 | 种子 3：0 未布通 | 选作最终版 |
| v7 | 再固定 CV7 去耦，8 个种子都没布通（最好剩 2 条） | 放弃 |

还试过两种做法，都没有帮助：
- 把 LED、USBOC 网络加进 `priority_net_classes`：在 v5 上反而更差；
- 加大到 60 轮、停滞上限 25：最好也剩 1 条。

## full-route-09 结果（已被 final-13 取代）

| 项目 | 结果 |
|---|---|
| 布线任务 | full-route-09，单核 140 s，0 未布通，202 个过孔 |
| 联合布线 | 20/20 对 |
| 路由器物理 DRC | 与输入基线相同（4 个 NPTH 外扩），新增 0 |
| SS 段偏差（预算 0.127 mm） | 最大 0.092 mm |
| TX 通道（预算 0.127 mm） | 0.083 / 0.049 / 0.116 / 0.004 / 0.074 mm |
| USB2（预算 0.254 mm） | 最大 0.109 mm |
| HSD0 分叉（预算 1.27 mm） | A 0.596 mm，B 0.606 mm；每条腿 2 次换层 |
| 编辑器导入 | 清掉 1467 段 / 184 孔，写入 1367 段 / 202 孔；清除校验 residual 0 |
| GND 缝合 | CV1、2、9、12、16 共 5 孔 + 6 段；缝合前后几何 DRC 0，连接错误 0。CV3、4、6、11 已有预布过孔，缝合器跳过 |
| 编辑器 DRC | 1 项（HSD0 整网长度 23.6 mil，豁免） |
| 保存 / 导出 | 已保存；epro 已导出 |

### final-09 电源审计（在 SES 上跑，不含缝合孔）

| | route-03 | 本轮 |
|---|---:|---:|
| 已知失败 | 46 | 10 |
| 通过 | 65 | 87 |

剩下的失败项：

| 检查 | 实测 | 上限 | 原因 |
|---|---|---|---|
| PORT1/3_VIN_HF | 6.23 mm | 5.5 mm | CPSW 在 CIPS 后面，PSW.6 到 CPSW 必须绕过 CIPS；两列焊盘之间只有 11 mil |
| PORT2/4_VIN_HF | 8.7 mm | 5.5 mm | 同上，路由器绕得更远 |
| PORT1–4_ISET | 6.22 mm | 6.0 mm | RIL*A 离 PSW.5 太远，最短可行路径约 6.2 mm |
| DECAP_CV7 | 8.74 mm，3 孔 | 4.5 mm，1 孔 | 直连位置被一条信号线占了；固定 CV7 后整板布不通（v7） |
| GND_NEAR_CV1.1 | 最近 0.64 mm | 0.5 mm | 预布阶段没有合法位置；缝合时在 (2148, −1680) 加了孔，连线 20.5 mil（约 0.52 mm），还没有重新审计 |

另有 55 项“未知”，大多是 GND 平面回流：审计不把铺铜轮廓当作连通的证据。这一类上一轮也是未知。

## 未完成，需要你处理或决定

1. **GND 平面证据**：56 项未知需要人工看一下编辑器里的铺铜孤岛和热焊盘，或者在审计里接入铺铜回填后的连通数据。
2. **HSD0 整网长度 DRC**（23.6 mil）：仍按豁免处理。
3. **E: 盘**：15:18 掉线时系统报过 NTFS 事务日志无法刷新。建议跑一次 `chkdsk E: /scan`。
4. 上一份报告里的这几项仍然有效：
   - 立创商城库存刷新；
   - MCP worktree 合并主线：本轮新增提交 `4160cb7`；
   - 高速信号完整性仿真。

## 文件

`runs/` 下的路径都相对于 `E:/HomeProject/free-router/runs/usb3-hub-20261209/`，该目录不进 Git。

当前版本（final-13）：
- 最终工程：`final-13/USB3-Hub-power-rework-13.epro`（SHA-256 `154b0aa2…b2617f64`）
- 截图：`final-13/img/`
- 布局移动：`power-rework/moves-port.json`（`plan_moves.py` 生成），应用计划 `run-full-route-11-moves-mcp.json`
- 预布线：`power-rework/prewires-v10g.json`（SHA-256 `86a097cb…d0ee7f`）；生成脚本 `power-rework/build_prewires.py`、`add_gnd_vias.py`、`check_guides.py`
- 布线任务：`full-route-13/work/backups/2026-12-10T09-11-49-053Z-909f586a/route-job.json`（SHA-256 `c9e7d9fe…79ec`）
- 审计与 sidecar：`full-route-13/independent-usb-layered-audit.json`、`independent-route-audit.json`、`route-validation.json`（SHA-256 `737e6958…ecfdddc`）
- 缝合证据：`stitch-13/apply-01/`，事务 `ee322390-5185-4e26-a49b-de7550b635bd`
- DRC、保存、统计：`final-13/drc-gate.json`、`save.json`、`metrics.json`
- 电源审计：`final-13/power-audit/power-audit.md`；编辑器快照 `final-13/power-audit-native-snapshot.json`

上一版（final-09）：
- 工程 `final-09/USB3-Hub-power-rework-09.epro`（SHA-256 `e8287911…4c196398`）
- 布线任务 `full-route-09/work/backups/2026-12-10T07-39-03-303Z-844340c5/route-job.json`
- 预布线 `power-rework/prewires-v6.json`；缝合 `stitch-09/apply-01/`（事务 `389a52e6-6787-4316-bd2a-e6efe98952ea`）
- 电源审计 `power-rework/remote-r09/v6s3/power-audit/power-audit.md`

MCP 改动：`D:\HomeProject\mcp-wt\usb-hub-validation` 的 `4160cb7`（`dsn_prep.py` 预布线，测试 202/202）。这一轮没有新的 MCP 改动。
