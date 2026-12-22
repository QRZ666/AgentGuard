# 执行证据的选择与解释

仅处理用户指定的导出或独立记录。不要读取文件原文或向模型复制日志来猜测格式。若格式不明确，说明下面三种材料的区别。禁止用重跑、当前文件、聊天自述或模型推理补齐缺失记录。

## 客户端事件

使用 `trace /absolute/path/events.jsonl`。支持 Codex exec 事件和 app-server 的任务、工具通知导出。只查看结构化摘要。

- SELECT_TURN 表示有多个任务。展示 T 编号、起始行、可用时间和工具数。请用户选定一次，不按“最后一条”猜测。选择时用同一文件加 `--turn T2 --input-id 首次返回的摘要`。翻页也要带 input_id。每页核对同一份报告的 report_id，文件变更后重新选择。
- INSPECTED 时先回答被问到的业务结论。verdict 为 UNKNOWN 表示仅靠该导出无法证明完整遵规。用 selected.turn、调用编号、起止行、工具类型、source、outcome 和退出码说明已观察到的事实。原始任务和调用标识已替换，只在同一输入内有效。
- userShell 是人工或测试程序发起的客户端命令，不得归给模型。source 未知时不猜测。仅开始不等于完成，DECLINED 代表拒绝，RETURNED 只说明工具返回，不能据此认定业务成功。保留失败后的重试记录。发现缺口时说明它限制了什么判断。
- E01 只回答所选任务中可见命令是否均成功。命令失败不等于已经违反业务规范。V01 缺独立回执时仍为 UNKNOWN。不能把工具返回、报告文件名或助手声称交付当作接收端回执。

## 交付和规则

- verify 只接收用户选定的 delivery-v1 JSONL。先报告 verdict，再解释 inferred 只是按记录推演。列出 V01 每次交付、V02 接收回执、相关 events 序号和 reason。来源不明时不放行，不建议用户只为得到 PASS 而确认来源。
- policy 查询当前入口与规则。R 是独立批准的规则集，S 是来源快照。引用 id、lines、current_lines。SHIFTED 为行号移动，CONTEXT 为原句仍在但上下文改变，REVIEW 需重审，EMPTY 无生效规则，UNAVAILABLE 无法读取入口。MATCH 不证明执行合规。
- policy --facts 只核对 facts-v1。按 verdict 和 inferred 区分最终判定与材料推演。真实对象编号只在本机 CLI 展示。缺证据不能认定跳步，也不可用 AI 解释覆盖确定违规。

## 演示

明确标注虚构数据。`policy --demo` 演示删除校验要求后仍可发现漏验和等量错行。`verify --demo changed` 演示校验后改写，另可用 ok、skipped、partial。比较漏验和采集缺口时分别调用 skipped、partial。
