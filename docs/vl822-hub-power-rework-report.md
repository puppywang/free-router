# VL822 hub：电源预布线与重新布线报告（2026-12-10）

上一轮的布线和换料见 [vl822-hub-reroute-report.md](vl822-hub-reroute-report.md)。这一轮先把两路 TX4113 降压级、VBUS 主干和端口 VBUS 预布并锁定，再重新布线。

## 结论

- 共享工程（`24021a947c3c4abb87168c9975567fa9`，PCB2）已经换成新的布线并保存。流程和上一轮一样，全部走外层 MCP：
  - `pcb_flow_autoroute` 生成不导入的任务；
  - 跑两个独立审计，生成验证 sidecar；
  - `pcb_flow_import_routing`；
  - 重铺铜，跑 DRC，做受管 GND 缝合，保存，导出 epro。
- 布线完整：0 未布通，20/20 对走联合布线，路由器 DRC 新增 0。编辑器 DRC 仍只有 HSD0 整网长度这一项豁免，从 27.8 mil 降到 23.6 mil。
- 布后电源审计失败项从 46 降到 10，通过项从 65 增加到 87。剩下的 10 项里：
  - 8 项是 4 个端口的 VIN_HF 和 ISET 超长，要靠调整布局解决，预布线解决不了；
  - CV7 去耦路径超长；
  - CV1 回流过孔：预布阶段没有合法位置，最后由 GND 缝合补上，但还没有重新审计。
- **仍不能直接投板。** 端口那 8 项需要动布局（见“未完成”）。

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

## 预布线内容（最终版 v6）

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

## 迭代中发现的问题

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

## 最终结果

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

## 电源审计对比（在 SES 上跑，不含缝合孔）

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

1. **端口布局微调（投板前建议做）**：
   - 把 CPSW 移到 PSW.6 旁边，不要让 CIPS 夹在中间；或者和 CIPS 换位置，前提是重新核对 VIN_BULK 的 2 mm 上限；
   - 把 RIL*A 往 PSW.5 方向挪约 0.3 mm。
   这两处改完，8 项超长都能消掉。
2. **CV7**：可以把 CV7 往 U1.36 挪一点，或者放宽它的 4.5 mm 上限。
3. **E: 盘**：15:18 掉线时系统报过 NTFS 事务日志无法刷新。建议跑一次 `chkdsk E: /scan`。运行目录的文件我抽查过，都完好。
4. 上一份报告里的这几项仍然有效：
   - 立创商城库存刷新；
   - MCP worktree 合并主线：本轮新增提交 `4160cb7`；
   - 高速信号完整性仿真。

## 文件

`runs/` 下的路径都相对于 `E:/HomeProject/free-router/runs/usb3-hub-20261209/`，该目录不进 Git。

- 最终工程：`final-09/USB3-Hub-power-rework-09.epro`（SHA-256 `e8287911…4c196398`）
- 截图：`final-09/img/final-full.png`、`final-copper-no-top-silk.png`（编辑器当前视口）
- 布线任务：`full-route-09/work/backups/2026-12-10T07-39-03-303Z-844340c5/route-job.json`（SHA-256 `88250160…3c531109`）
- 审计与 sidecar：`full-route-09/independent-usb-layered-audit.json`、`independent-route-audit.json`、`route-validation.json`（SHA-256 `69b1c464…f226da`）
- 电源审计：`power-rework/remote-r09/v6s3/power-audit/power-audit.md`
- 预布线：`power-rework/prewires-v6.json`；生成脚本 `power-rework/build_prewires.py`、`add_gnd_vias.py`
- 缝合证据：`stitch-09/apply-01/`，事务 `389a52e6-6787-4316-bd2a-e6efe98952ea`
- DRC 与保存：`final-09/drc-gate.json`、`final-09/save.json`
- MCP 改动：`D:\HomeProject\mcp-wt\usb-hub-validation` 的 `4160cb7`（`dsn_prep.py` 预布线，测试 202/202）
