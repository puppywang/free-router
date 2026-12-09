# VL822 USB3.1 Gen2 一分四 hub：换料与重新布线报告（2026-12-10）

## 结论

- 共享的嘉立创 EDA 工程（`24021a947c3c4abb87168c9975567fa9`，PCB2）已清掉原布线，器件换成库存料号，并通过外层 MCP 完整走了一遍重新布线、导入、重铺铜、DRC、GND 缝合、保存的流程。
- 布线完整：0 未布通，20 对差分对全部走 P/N 联合布线，所有逐路径偏差都在预算内。整个流程（fork、free-router、MCP）是正常、稳定可用的。
- 编辑器 DRC 最终剩 1 项：HSD0 整网长度差 27.8 mil，超过编辑器的全局 10 mil。这是分叉网络按整网度量导致的，作为已知豁免保留（见“豁免”）。
- **这块板现在还不能直接投板**：布后电源审计没有通过。电源路径偏长、偏窄，部分 GND 回流过孔离焊盘偏远（见“未完成”第 1 条）。
- 最后一步的立创商城库存刷新没有做成：主 Chrome 里没有登录商城，需要你登录后共享一个商城标签页。

## 做了什么

1. 换料：器件改用库存料号。VL160 去掉，USB-C 的 SuperSpeed 改为固定插入方向；EA3036 换成两颗库存 TX4113。这些都是你在 Pi 会话里确认的。
2. MCP 布线：`pcb_flow_autoroute` 用 `doImport:false` 生成不可变的布线任务。
3. 两个独立审计都在任务冻结的输入上运行：`audit_usb_layered.py` 逐路径分层检查，`audit_final_route.py` 检查连通性和线宽。
4. 生成验证 sidecar，再用 `pcb_flow_import_routing` 按 job 和 sidecar 的 SHA 导入。
5. 重铺铜，跑原生 DRC，用受管执行器做 GND 缝合，保存，导出 epro。
6. 全程单核：Java 用 `ActiveProcessorCount=1`，路由器 1 线程，没有并行跑重任务。

## 最终结果

| 项目 | 结果 |
|---|---|
| 布线任务 | full-route-03，内核 COMPLETED，187 s，0 未布通，176 个过孔 |
| 联合布线 | 20/20 对 |
| 路由器物理 DRC | 输出冲突集合与输入基线完全相同（4 个 NPTH 外扩带来的冲突），新增 0 |
| SS 段偏差（预算 0.127 mm） | 最大 0.092 mm |
| TX 通道（过 AC 电容求和，预算 0.127 mm） | 0.083 / 0.049 / 0.116 / 0.004 / 0.074 mm |
| USB2（预算 0.254 mm） | 最大 0.111 mm |
| HSD0 Type-C 分叉（预算 1.27 mm） | A 路径 0.703 mm，B 路径 0.699 mm；两条腿各 2 次换层 |
| 最小线宽 | 5 mil |
| 编辑器导入 | 清掉上一版的 1457 段走线 / 175 个孔，写入 1458 段 / 176 个孔；1365 条受保护记录未变 |
| GND 缝合 | CV1、2、4、7、9、12、14、15 共 8 个孔 + 9 段短线；缝合前后几何 DRC 都是 0，连接错误 0 |
| 编辑器 DRC | 1 项（HSD0 整网长度，豁免） |
| 已保存 | 是；epro 已导出 |

## 决定与豁免

- **HSD0 预算 1.27 mm（50 mil）。** Type-C 的 A6/A7 和 B6/B7 两组引出长度差 1.4 mm，主干只能居中。现在 A 路径是 N 长 0.70 mm，B 路径是 P 长 0.70 mm，两种插入方向对称。480 Mb/s 下 1.27 mm 约 8 ps。
- **编辑器 HSD0 长度项按豁免处理。** 编辑器拿 HSD0+ 和 HSD0− 的整网总长比较，分叉网络的总长不是任何一条真实信号路径的长度。我试过给 HSD0 单独设 50 mil 的规则：规则能加上，但 `overwriteNetRules` 返回成功、实际却不生效。所以已把规则配置和网络规则恢复原样，回读与修改前逐字节一致。为了凑整网数字去改几何，只会让某条真实路径变差，所以没有这样做。
- **VCC_1V 线宽 20 mil，VCC_3V3 12 mil。** 默认 40/20 mil 时还剩 16 处没布通，降到这个宽度才全部布通。代价体现在电源审计里。
- **没用 local connection guides。** 带上时整批被拒（BUCK1_VIN_BULK 被挡）。最终只用了端点引导和 17 条电源引脚逃逸引导。
- **布线顺序：** 优先网络 `$1N5348,$1N5351,SSRX1±,HSD1±`，种子 1。

## 过程中发现并修复的问题

| 仓库 | 提交 | 内容 |
|---|---|---|
| freerouting-fork | `60edd113` | 联合布线先布优先网络，并按 `priority_net_classes` 的顺序排（否则 HSD1 或 TX1 会丢出线通道） |
| freerouting-fork | `52897ceb` | 验证文档：最终结果、关闭联合布线时的等价性 |
| MCP worktree | `c47f30f` | 路由验证：分叉 USB2 对的显式预算，限定在 0.254–1.27 mm |
| MCP worktree | `666d690` | `dsn_prep.py`：多边形椭圆槽孔也外扩 6.5 mil。第一次导入后，HSD0+ 离 USB5 槽孔只有 9.1 mil，编辑器要求 11.8 mil |
| MCP worktree | `b4020ea` | 缝合门槛：差分对整网长度误差不算几何错误，但缝合前后必须完全一致 |
| free-router | `d55b694` | 焊盘使用 DSN 的真实铜形状，按同网匹配 |

- 测试：MCP 199/199，free-router 187/187（含新增 3 个），fork 相关测试此前已通过。
- 新 jar 在关闭联合布线时，RC4/H723 的种子 0/1 共 4 次输出与原生 Freerouting 逐字节一致。
- 第一次 MCP 任务失败的原因是工作目录缺 `sch.json`，先跑一次只读 analyze 就解决了。

## 缺货清单（8 个料号，21 个位号）

| LCSC | 型号 | 封装 | 数量 | 位号 |
|---|---|---|---:|---|
| C2841047 | VL822-QFN76 | QFN-76 9×9 | 1 | U1（按你的决定单独采购） |
| C307331 | CL05B104KB54PNC | 0402 | 10 | CTX1–CTX10 |
| C128464 | EEEFT1V101AP | 6.3×6.6 电解 | 4 | C1、C3、C5、C7 |
| C76948 | GRM1555C1H120JA01D | 0402 | 2 | CX1、CX2 |
| C91750 | X1E0000210139 | 3225 晶振 | 1 | X1 |
| C138014 | RC0402FR-072ML | 0402 | 1 | RVD |
| C191123 | ERJ2RKF1002X | 0402 | 1 | RDN |
| C400604 | ERJ2RKF1242X | 0402 | 1 | REXT |

库存里的数量是历史采购累计，不是扣掉消耗后的实盘数。

## 未完成，需要你处理或决定

1. **电源布局返工（投板前必须做）。** 布后电源审计 `postroute_power_audit.py` 在最终 SES 上的结果是 FAIL：46 项已知失败、41 项未知。这次跑的是缝合之前的 SES，新加的 8 个缝合孔没有计入。失败都不是断路，而是：
   - 19 处 GND 回流过孔不在焊盘 0.5 mm 内；
   - 12 处路径超出长度上限，例如 BUCK 输入 4.5 mm（上限 3.5 mm），端口高频去耦最长 7.7 mm（上限 5.5 mm）；
   - 9 处欠宽：BUCK 输出要求 30 mil，实际 20 mil（1V）和 12 mil（3V3）；CV13–CV17 有 5 mil 缩颈；
   - 6 处缺并联电源过孔（VBUS 主馈线和两个端口输出）。

   之前的 IR 评审也建议 VCC_1V 常规 40 mil、公共干线 60 mil；核心电压最坏余量只有 17.8 mV。建议把电源级（两颗 TX4113 及其输入/输出电容、电感）和 VBUS 主干先手工或用引导预布并锁定，再让路由器布其余部分。
2. **9 个核心去耦电容没有缝合孔。** CV3、5、6、8、10、11、13、16、17 的缝合点被走线占了。目前测得经走线到最近 GND 过孔的距离分别是：CV3 305 mil、CV10 230 mil、CV11 179 mil、CV5 138 mil、CV16 111 mil、CV6 96 mil，其余在 80 mil 以内。这件事适合和第 1 条一起处理。
3. **立创商城库存刷新。** 主 Chrome 打开商城会跳转到登录页，我没有代为登录，也没有导出任何凭据。请登录商城后共享一个商城标签页；之后按 `runs/usb3-hub-20261209/final-capture-analysis-inventory-steps.md` 第 3 节执行：先 validate 预览，再 publish 一次。
4. **MCP 合并主线。** 修复都在 worktree `D:\HomeProject\mcp-wt\usb-hub-validation`，分支在 `a43a26e` 之上新增 3 个提交。之前对主 checkout 快进被拦截过，需要你来合并。
5. **高速信号完整性没有仿真。** 现在的检查是几何偏差、换层对称和参考平面。10 Gb/s 的阻抗、回损和过孔残桩还需要叠层确认或仿真。

## 文件

- 最终工程：`E:/HomeProject/free-router/runs/usb3-hub-20261209/final-03/USB3-Hub-final-routed.epro`（SHA-256 `c6e82953…4ece61`）
- 截图：`E:/HomeProject/free-router/runs/usb3-hub-20261209/final-03/img/final-full.png`、`final-copper-no-top-silk.png`（编辑器当前视口，不是整板）
- 布线任务：`E:/HomeProject/free-router/runs/usb3-hub-20261209/full-route-03/work/backups/2026-12-09T23-43-27-155Z-7b5dae9d/route-job.json`（SHA-256 `d254a671…71a6dd`）
- 审计与 sidecar：`full-route-03/independent-usb-layered-audit.json`、`independent-route-audit.json`、`route-validation.json`
- 电源审计：`full-route-03/power-audit-ses/power-audit.md`
- 缝合证据：`stitch-01/apply-02/`，事务 `91b4d585-2b7d-4119-b2be-429511ad3160`
- DRC 与保存：`final-03/drc-gate.json`、`final-03/save.json`
- 关闭联合布线的等价性：`off-equivalence-888646/results.json`
- 丝印：电源标签 “5V IN / SHARED POWER LIMIT” 原本压在 CTX9/10 上，已移到 (850, −2010)，那里没有元件。

以上 `runs/` 下的路径都相对于 `E:/HomeProject/free-router/runs/usb3-hub-20261209/`，该目录不进 Git。
