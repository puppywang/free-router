# 控制线扇出与布局联合优化

2026 年 12 月 12 日，VL822 的 55 × 55 mm 六层 PCB2_2 保存后，钻孔投影接触贴片焊盘的过孔从 58 个降至 **32 个**。整板保留 197 个过孔、1,466 段线、129 个器件，BOM 未变。[立创 DRC](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/groundverified-audit/drc.json) 为 0。[独立连通图](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/groundverified-audit/summary.json) 的未布通及悬空列表均为空。

## 本次保存与复现

| 保存阶段 | 普通信号重叠 | GND 重叠 | 供电重叠 | 总重叠 | 整板孔数 |
| --- | ---: | ---: | ---: | ---: | ---: |
| [起点](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/branchverified-audit/summary.json) | 22 | 32 | 4 | 58 | 200 |
| [短网重布与相邻支路让位](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/escverified-audit/summary.json) | 4 | 32 | 4 | 40 | 197 |
| [移动 RUP4](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/passverified-audit/summary.json) | 3 | 32 | 4 | 39 | 197 |
| [移出独立地孔](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/groundverified-audit/summary.json) | 3 | 25 | 4 | 32 | 197 |

重叠按同网钻孔圆与实际贴片焊盘铜形相交或相切计数。一个孔接触多个焊盘只计一次。25 个剩余地孔中有 9 个属于 U1.77 散热阵列。装配工艺、阻抗和实物信号完整性仍需验证。

- PORT_EN1_N 改为同面连线，移除两个过孔。LED3 和相邻短网联合重布，LED3.2 到 RL3.2 从两孔变一孔。两条相关路径分别缩短约 0.033 mm 和 0.976 mm。
- RUP4 以原点为基准平移 −4、−12 mil，旋转由 135° 改为 225°。原孔保留，8 mil 的直线供电主干不变，新增约 22.71 mil 垂直分支。实际信号路径增加 0.21732 mm，预算为 0.25641 mm。
- 7 个独立地孔用 10 mil 线接到焊盘中心。L2 和 L5 每层均核实 85 个地孔的完整孔环覆盖和 112 个异网孔的避空。RGPE1 的地孔兼作 SSRX1 回流，未找到保持距离和间距的替代位置。
- [分层路径复核](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/groundverified-audit/layered.json) 通过 20 对差分线、21 组端点、5 条串联 TX 通道。25 处回流检查结果与初始版一致。SSRX0 未耦合中段为 0，含孔壁长度差约 0.000004 mm。HSD0 仍有一项过孔位置告警，详见[镜像接口的两个端点约束](file:///E:/HomeProject/free-router/docs/branch-refinement.md)。
- [Freerouting 冻结检查](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/freeze-groundverified/report.json) 的线距、孔距违规为 0。原始导入的未连组由 19 降至 8，悬空孔提示由 20 降至 7，悬空线端提示由 42 增至 45。登记焊盘端点后两版均为 16 个线端提示。进一步登记同网铜内接触后仍有 GND、VCC_1V、VCC_3V3 三组未连提示和 22 个线端提示。诊断用的辅助线没有回写到设计。

从仓库根目录在 PowerShell 运行下列命令。需要保留本地快照及规则文件，输出目录应为新目录。去掉 `--readback-source` 可只生成候选，不连接在线编辑器。

```powershell
$case = 'runs/vl822-joint-20261212'
python -B -m free_router refine --work "$case/branchverified-audit" `
  --layer-z runs/usb3-hub-mini-live-20261211/verified-55-six/p4-3313-z.json `
  --channels runs/vl822-tool-limit-20261212/channels.json `
  --escape-pads --escape-passives --escape-grounds `
  --native-source "$case/branchverified.source" `
  --readback-source "$case/groundverified.source" `
  --out "$case/fanout-local-$(Get-Date -Format yyyyMMdd-HHmmss)"
```

[联合重放报告](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/fanout-checked/report.json) 中，`readback` 的线和孔最大坐标误差均为 0。核对了 15 个普通网的 33 组端点路径。回读代码还核对组件身份、位置和角度。真实编辑器仍承担写入前指纹与图元锁检查、命令组、重铺、原生 DRC、保存及再次导出。回放命令只读这些文件。

## 工具的适用范围

| 开关 | 搜索与验收 |
| --- | --- |
| `--escape-pads` | 对 2 至 3 个端点的普通信号网尝试同面重建、单孔跨面、局部扩展到多个弯折、与相邻两脚器件另一端联合改线。候选使用实际焊盘铜形、编辑器间距、网络规则和受保护预布线。新孔环与同网焊盘至少留 2 mil。 |
| `--escape-passives` | 对带普通信号端和直通供电端的两脚电阻，在 2 mil 网格内尝试平移及直角旋转。保持原过孔，检查封装外形及焊盘，供电直线等宽分段，新增垂直支路最长取 40 mil 和四倍原线宽的较小值。 |
| `--escape-grounds` | 只处理有明确地线宽度、至少两层地平面、支路独立的 R、LED 或 Q 类小器件。其他端须为普通信号，原引线至多一段且两端均在盘内。新引线为单段，最长 36 mil。避开散热阵列、去耦、共用孔、保护孔及会拉远高速回流的位置。 |

三项均要求已连通的直线板、层中心高度和编辑器间距矩阵。可用 `--lock-net`、`--lock-part`、`--move-limit`、`--joint-budget` 限定搜索。默认普通信号路径增长不超过原长的 5% 且不超过 1 mm。减少换层时路径总长及孔壁长度均不得增长。控制线与被动器件两步共用第一次修改前的预算。遇到超限时记录已评估方案中最大超限量最小的候选，保留拒绝原因。

`--escape-grounds` 配合原生源文件检查单个实心铺铜区域的封闭外轮廓和避空轮廓。支持直线及不超过 180° 的圆弧，弦近似误差上界 0.005 mil。用异网过孔中心与避空圆弧中心配准。缺少重铺结果、图形不支持、坐标不匹配或新地孔的完整孔环未被覆盖时拒绝回读验收。该检查只验证孔周围的局部铜形。

## 第一阶段剩余的三处普通信号重叠

对已保存版本[再运行一次](file:///E:/HomeProject/free-router/runs/vl822-joint-20261212/fanout-remaining/report.json)未生成改动。下表为本轮已评估的局部候选，超限值均按最差端点列出。搜索范围有限。

| 当前盘中孔 | 约束最紧的路径 | 允许增加 | 候选增加 | 超出 |
| --- | --- | ---: | ---: | ---: |
| QPE3.3 | PSW3.4 到 QPE3.3 | 0.205 mm | 0.483 mm | 0.278 mm |
| RUP3.2 | RUP3.2 到 RVD.2 | 0.482 mm | 0.881 mm | 0.398 mm |
| RVD.1 | U1.43 到 RVD.1 | 0.309 mm | 1.311 mm | 1.001 mm |

后两条约束共用 RVD。[第二阶段](file:///E:/HomeProject/free-router/docs/joint-escape.md) 通过调整 RVD、QPE3 以及相邻的两对差分线，已消除这三处重叠，保留原路径增长上限。
