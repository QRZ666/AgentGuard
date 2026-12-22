# AI 语义规则草案

草案通过校验后，可在终端[逐条审核、批准并核对记录](policy.md)。未批准的规则不参与核验。

## 通过对话生成

> $agentguard 根据我提供的脱敏规范和提取结果，为指定目录生成 AI 语义规则。列出适用条件、例外、证据和待确认项。为能模拟的规则各做正反例，校验后给我 draft-v1 JSON。

模型在当前对话里完成理解和起草。使用者可以选定并同意模型接收具体的 SKILL.md 行，也可以自己提供脱敏片段。未明确选择原文时，助手使用 extract 的结构化线索和对话中已经提供的业务上下文。遇到线索不够的要求应当保留缺口。宿主模型可能联网，本地 Python 代码不连接外部模型，不执行待审脚本，不触发后台监听。

## 从一个容易误判的例子开始

[库存示例](examples/inventory/SKILL.md)要求每个仓库每个品项的明细都要保留。假设输入为 A/X、A/X、B/X，输出为 A/X、B/X、B/X。总行数和品项集合都一样，但 A 仓少一条，B 仓多一条。模型把这句话映射为检查两个字段的组合及出现次数。另一条关于单位换算的要求没有确定答案，进入人工复核。

在仓库根目录复现[示例草案](examples/inventory-draft.json)的检查过程。

```bash
agentguard rules docs/examples/inventory --lines 3,4 --text
agentguard rules docs/examples/inventory --draft docs/examples/inventory-draft.json
agentguard rules docs/examples/inventory --draft docs/examples/inventory-draft.json --out .local/rules-demo
```

第一条只在终端显示所选正文。第二条在内存中模拟。第三条新建目录，保存可复用的 draft.json 和便于评审的 report.md，拒绝覆盖和写入目标目录。独立 CLI 负责选行、校验和模拟，生成自然语言规则需通过对话入口。对话助手只从标准输入接收草案，不会自动写盘。

尝试把第二个模拟样例的 expected 改成 PASS，保留输入输出不变。重新校验时应报告一次不匹配，并说明缺少 1 行、多出 1 行。只改动示例 SKILL.md 的一个字符再复测，旧草案应提示版本不符。请在副本上试验。

## 如何阅读规则

每条规则包含稳定编号、来源行、适用条件、要求、例外与范围、证据、待确认问题和模拟方式。规则编号由起草者指定，重新起草时需自行核实对应关系。完整字段约定见[生成流程](../skills/agentguard/references/rules.md)。

| 模拟方式 | 能检查的部分 | 不能据此推断的内容 |
| --- | --- | --- |
| before | 同一对象每次触发前最近一次前置步骤是否成功 | 对象标识真实、任务必须触发、采集记录可信 |
| multiset | 两组标识及每种组合的出现次数相等 | 输入范围选得正确、值本身正确 |
| rate | 用原始计数比较严格大于整数百分比的分支，并核对一项布尔观察值 | 统计口径正确、模型已读懂全部例外 |
| manual | 保存人工复核理由和证据要求 | 自动放行或违规结论 |

模拟样例需自行保证前提成立。when、require、exceptions 和 evidence 是人读说明，Python 只处理 check 声明的有限逻辑。比如单案规则应只给已满足整批出报告前提的模拟输入。若例外改变结论且无法隔离，应使用 manual。带 question 的规则强制使用 manual。

## 校验边界

- input_id 绑定入口文件全部字节，不涵盖关联脚本。draft_id 绑定规范化后的整份草案及用例。修改原文后应重新审阅，不要只替换指纹。
- 校验器检查字段、类型、正文行号、重复编号和部分数字表达式。引用位置存在不保证释义正确。模拟结果只反映给定样例，模型自己出的题不能独立证明准确率。
- status 固定为 DRAFT，approved 固定为 false。没有接入 verify 的正式规则集。退出码 0 表示草案处理完成且没有模拟预期冲突，1 表示输入错误，3 表示模拟结果与预期不一致。没有样例也不表示规则已经过测试。查看 JSON 中的 missing_positive_or_negative 了解哪些可模拟规则还缺少与预期一致的正反例。
- 对话入口读取选定正文时必须传入先前核对的 input_id，避免文件修改后返回不相关的行。正文提取会移除部分 Markdown 标记。不要选择含凭据、真实客户资料或敏感指令的行。草案与样例也可能含私人信息。
- 每份草案最多 512 KiB，100 条规则和 300 个用例。模拟数据仅用虚构编号。所有未支持的检查类型均拒绝，不接受模型提供的代码或命令作为执行逻辑。

## C06 复测记录

2026-12-20 以库存示例第 3、4 行为选定片段，生成一条逐行对账规则和一条人工复核规则。已安装的对话入口在入口指纹匹配时只返回选定行。用以下命令复查草案。

```bash
python3 -I ~/.codex/skills/agentguard/scripts/invoke.py rules "$PWD/docs/examples/inventory" --draft - < docs/examples/inventory-draft.json
.venv/bin/python -m unittest discover -s tests -p test_rules.py -v
```

预期 W02 的两例分别为 PASS 和 FAIL，W03 保留待确认问题。测试还对比提取前后的交付回放，结果保持不变。见[回归测试](../tests/test_rules.py)。测试不涉及真实案件记录或自动批准。
