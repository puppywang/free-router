# 布线证据与通过门槛

`bench`、`score` 和 EasyEDA MCP 分别读取布线结果，但必须使用同一份物理违规证据。该门槛只判断所声明的几何、连通和线宽条件，不替代编辑器原生 DRC、阻抗计算或实板信号完整性验证。

## 为什么不能相减违规总数

输入有 4 条违规、输出仍有 4 条，不能证明没有新增：可能消除了 1 条旧违规，又产生了 1 条新违规。`violation_count_delta` 仅供诊断；它不参与放行。

新引擎在完整输出文件名后追加 `.violations.json`，例如 `route.ses.violations.json`。文件包含以下契约：

```json
{
  "schema": "freerouting-clearance-diff/v1",
  "inputDsnSha256": "实际 DSN 字节的 64 位小写 SHA-256",
  "outputSesSha256": "实际 SES 字节的 64 位小写 SHA-256",
  "baseline": [
    { "type": "clearance", "layer": 0, "identity": "稳定物理身份" }
  ],
  "output": []
}
```

`type` 只允许 `clearance` 或 `hole-to-hole`；`layer` 是非负整数。`identity` 由引擎根据参与对象的网络、几何、违规位置及间距要求生成，不能仅使用可能重排的对象 ID。完全重合的多个对象也必须保留各自稳定的实例身份。

## 验证顺序

1. 读取当前 DSN / SES，验证 SHA-256 与证据相符。
2. 验证 schema、数组、记录类型与唯一性；不接受重复记录、缺字段或部分集合。
3. 检查日志的最终绝对违规数等于 `output` 数量。日志明确报告输入违规数时，也须等于 `baseline` 数量。
4. 比较 `(type, layer, identity)` 集合。`output - baseline` 必须为空；同时报告已消除的旧违规数量。
5. 检查布线器和独立铜图报告的未连通数、工厂最小线宽、退出状态及超时终止状态。

解析器限制证据文件为 32 MiB、每个集合最多 100,000 条。超限、损坏、哈希不匹配或新增违规都会使 `gate` 失败。已有证据文件不合法时，不会降级为旧引擎路径。

旧引擎没有 sidecar 时，仅兼容原始输入、输出违规数均为零的结果；未知计数不能视为零。`score` 没有 `--router-log` 时可以报告 `connectivity_gate`，但完整 `gate` 保持失败，因为仅凭连通性无法证明间距合规。

## 作业与文件绑定

`bench.run_router` 在启动前捕获输入 SHA，并删除同名旧 sidecar。路由结束后，当前输入仍须匹配启动时的 SHA，防止作业中替换输入后拿另一组文件做验证。已检查的 sidecar 也记录自身 SHA；复核同一结果时，原 sidecar 消失或被替换都会失败，不能退回旧引擎零计数路径。

`gate` 表示文件与日志能够支持的布线几何门槛；已知的非零退出或强制终止仍会令它失败。`completion_verified` 单独表示掌握正常退出的原进程结果，`job_gate` 同时要求几何门槛与正常退出证据。独立 `score --router-log` 没有原进程状态，因此不会把日志末尾的完成计数当作已验证的进程退出；其 `completion_verified` 和 `job_gate` 为 false。MCP 导入另外检查原路由执行的成功状态，不以 standalone score 替代作业验收。

配套 EasyEDA MCP 的只读 `pcb_flow_autoroute(doImport:false)` 保存唯一作业目录，其中包括原 PCB 源及指纹、输入 DSN、输出 SES、sidecar 和首次路由证明。后续 `pcb_flow_import_routing` 接受原 `jobPath` 和原 `jobSha256`，重新核对这些文件和当前 PCB 指纹；页面在清铜前还核对将要导入的 SES 字节 SHA。这样可以直接导入已通过的结果，同时拒绝把三份路由文件整体替换为另一组自洽文件后冒用原作业。

只运行 DSN 的路由入口没有原 PCB 快照，不能凭其 SES 临时构造可导入作业。当前编辑器最终验收须另跑原生 DRC；不能把布线前的开路错误作为最终豁免基线。

## 回归覆盖

定向测试覆盖：同数量但新增物理违规、数量下降但仍有新增违规、证据重复或损坏、日志数量不符、DSN / SES 哈希变化、作业开始后替换输入、整组文件一致替换、未知计数、非零退出和缺少布线器报告。最低线宽、未连通与现有评分测试一起运行，避免只验证证据解析而漏掉最终放行条件。
