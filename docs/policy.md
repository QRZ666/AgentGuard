# 规则审批与版本核对

维护者审核一条要求后，哪怕新版 Skill 把原句删了，AgentGuard 仍能按原来的要求查记录。先运行一个完全在内存里的例子。

```bash
agentguard policy demo
```

示例给库存报告设了两条规则。W01 要求交付前成功校验同一版本，W02 要求保留每条明细及其出现次数。第一轮只插入注释，两个行号顺移。第二轮删除校验要求，模拟交付没有对应校验，输出还把 A、B 写成了 B、B。结果同时报告 W01 漏验、W02 缺少 A 和多出 B。演示不访问本地项目、数据库或真实执行记录。

## 把一项草案变成基准

在仓库根目录打开终端。下面的库存练习使用新建的临时目录，不影响已有登记。全程无需后台服务。

```bash
demo=$(mktemp -d)
export AGENTGUARD_HOME="$demo/data"
cp -R docs/examples/inventory "$demo/"
agentguard track "$demo/inventory" --yes
agentguard policy approve inventory --draft docs/examples/inventory-draft.json --rule W02 --preview
```

先阅读[原始说明](examples/inventory/SKILL.md)和[草案](examples/inventory-draft.json)，核对适用范围、例外、证据和实际检查方式。确认后可在同一终端继续。

```bash
agentguard policy approve inventory --draft docs/examples/inventory-draft.json --rule W02
agentguard policy status inventory --details
agentguard policy history inventory
```

命令展示待批准规则，更新时也展示旧规则。输入终端显示的确认码才会保存，直接回车取消。确认码帮助防止误操作，不验证操作者身份。对话入口只能查询、演示和按指定记录推演。

- S1、S2 是追踪保存的文件快照。R1、R2 是单独批准的规则版本。文件基准 baseline set 和规则审批互不替代。
- 每次只合并指定的编号，可重复指定 --rule。草案未包含的旧规则继续生效。使用同一编号可更新，历史版本保留。每个版本最多 100 条生效规则。
- 草案文件应独立放在被审目录外。批准时核对登记项目最新快照和磁盘 SKILL.md 的字节，审核期间基准或入口变化会取消保存。若入口尚未记录，先核对改动，再用 agentguard snapshot 项目名 手动保存。
- 每条可模拟规则需有符合预期的正例和反例。存在未决问题、预期不匹配或缺少必要样例时拒绝批准所选项。示例中的 W03 有未决问题，只能继续修订。无歧义但只能人工复核的 manual 规则可以登记，自动核验始终为 UNKNOWN。
- 停用必须另行指定编号、填写理由并确认。停用只改变新版本，历史批准记录及其来源快照继续保留，会占用本地空间。

## 导入明确指定的脱敏记录

```bash
agentguard policy template inventory --run-id Run1 > "$demo/facts.json"
agentguard policy check inventory --facts "$demo/facts.json"
```

初始模板没有证据，返回 UNKNOWN。模板包含 schema、project、run_id、input_id、policy_id 和 facts。前两个摘要分别绑定本次要检查的入口内容和所选规则版本。不读取聊天记录，不执行被测 Skill。若要审计历史执行，应在生成模板和核验时同时指定匹配的 --at 和 --revision，保留记录生成时的版本信息。

要复现错行演示，把模板内的 facts 值改成下面的对象，保留其余字段，再运行上面的 check 命令。

```json
{
  "W02": {
    "complete": true,
    "input": [{"store": "A", "item": "X"}, {"store": "B", "item": "X"}],
    "output": [{"store": "B", "item": "X"}, {"store": "B", "item": "X"}]
  }
}
```

本机报告会列出少了哪一项、多了哪一项和各自次数。对话入口仅返回数量和原因，省略真实任务编号和对账对象。输入最多 512 KiB，字段类型见[规则格式](../skills/agentguard/references/rules.md)。只用脱敏编号，避免写入真实内容。

| 检查方式 | 每个规则编号下应提供的材料 |
| --- | --- |
| multiset | 同口径的 input、output 两组明细。每条仅含规则指定的键，每组最多 1,000 行 |
| before | events 按发生顺序列出本任务的前置和触发事件，最多 1,000 条。subject 绑定对象和版本。前置事件的 ok 表示成功与否，未知时填 null |
| rate | scope、count、total、observed。用原始计数比较严格大于的百分比，分母为零或缺少相应观察值时为 UNKNOWN |
| manual | 不填，始终交给人工判断 |

只有独立采集且覆盖相应范围时才设 complete 为 true。采集不完整时只提供 `{"complete":false}` 或省略该项。模型自述不算独立证据。工具仅计算 check 里表达的部分，条件与例外仍需人核实。

**如何看结论**

- inferred 是按提交材料推演的结果。默认 verdict 为 UNKNOWN，即使推演发现差异。只有操作者已独立核实来源、版本、适用范围和完整性时，才可在终端用 --confirm-source 声明。示例数据不应据此当作真实记录。
- 已确认来源时，确定违规优先保留为 FAIL。正文有需要复核的变化时不自动放行。其余情况依次考虑 UNKNOWN、PASS 和全部不适用的 N/A。未批准任何规则时显示 EMPTY，未做核验。
- check 退出码 0 表示已通过，1 表示操作失败，2 表示已确认来源的违规，3 表示证据不足、无可用规则、全部不适用或待复核。status 发现需复核、空基准或不可读入口也返回 3。demo 运行完成返回 0。
- verify 仍用于独立的交付事件 JSONL。policy check 使用 facts-v1，不能把两份结果混为对整段会话的认证。

## 检查改版和查看旧规则

```bash
agentguard policy status inventory
agentguard policy status inventory --revision R1 --at S1 --json
agentguard policy check inventory --revision R1 --at S1 --facts "$demo/facts.json"
agentguard policy retire inventory --rule W02 --reason "练习结束" --preview
unset AGENTGUARD_HOME
```

默认按当前磁盘入口核对最新规则，不自动保存快照。仅空行、独立单行 HTML 注释造成的位置移动可显示 SHIFTED。原句仍在但其它正文变化显示 CONTEXT。原句消失、改写或重复导致定位不唯一显示 REVIEW。入口不可用时显示 UNAVAILABLE 或报告读取错误。无法由行号匹配推断含义是否等价，也不会据此修改规则。

规则版本及其来源快照保存在项目之外的本机 SQLite 中。草案的模拟示例和导入的 facts 不另行入库。入口摘要只覆盖 SKILL.md，不覆盖脚本、依赖或整个会话。摘要用于检查内容匹配，不能抵御拥有本机同等写入权限的进程篡改数据库。

## 2026-12-22 验收记录

[自动化测试](../tests/test_policy.py)中，A05 先在原要求前插入注释，静态发现保持一致。删除要求后规则版本标识仍相同，可信模拟漏验判为 FAIL。A06 的输入输出各三行，结果精确定位 A/X 少一次、B/X 多一次。另在临时库存目录完成交互批准 R1、停用 R2 和按 R1 查询 S1 的完整演练。
