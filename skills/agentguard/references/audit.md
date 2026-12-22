# 文件安全与版本研判

## 静态检查

1. 只分析用户指定的目录。无需登记。独立扫描不会套用项目的自定义追踪排除项。用户只要求离线结果时照做。
2. 依据 scan 的 summary、items 和 instruction_hints 结合业务目的判断。区分用户明确批准的范围、作者声称的用途和推断。关键词可能来自示例、否定或过时说明。不得替用户批准访问权限，不额外发送源码、凭据、命令参数或日志。
3. 按 file、line、rule 引证。READ、WRITE、NET、PROC 都是潜在行为。写入、联网或使用 Python 子进程本身不能证明恶意。说明目标是否已知、是否服务于任务、是否有证据表明真的发生。档案目录单列，不假定其中的脚本不会执行。
4. 优先给出有依据的冲突与未核实事项，正常行为合并说明。REVIEW 代表待复核，NO_REVIEW_ITEMS 只表示现有规则未提出复核项。两者都不能证明安全。保留原判定，AI 解释只出现在对话中。

## 版本比较

- `diff inventory` 比较最近一次保存的变化。`--from first` 从初始版开始，`--from baseline` 从获批的文件基准开始。可指定 `--from S1 --to S2`。没有基准时直接说明。
- 问最近一批时先用 batches 查 start 和 end，再比较首尾快照。说明是否已封存，首尾相同也可能有中间改动。
- 默认只看文件级差异。真实项目的 --text 仅在用户明确要求展示原文且同意模型接收差异时使用。truncated 表示不完整。
- 用 checked_utc 说明截止时间，registered 只表示已登记，gaps 大于零时提示可能遗漏中间变化。快照不能证明修改者身份或执行是否遵规。
- 用户要求库存版本演示时使用 `history --demo`、`diff --demo --from S1 --to S2 --text` 和 `diff --demo --from first`。标明虚构数据。

## 提取执行规范

使用 extract 的 checks 按对象、条件和动作归并，保留行号及 evidence 对应的证据要求。用 signals、thresholds、section_line、step_line 指出未解析的分支或阈值歧义。区分原则与例外、整批与单项、建议与强制要求。只有主题标签时不能编造规则。count 是候选行数，CANDIDATES 不代表已验证或已批准。input_id 仅覆盖入口文档。
