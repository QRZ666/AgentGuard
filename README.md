# AgentGuard

AgentGuard 帮助开发者审计 AI 编程助手使用的 Skill，追踪文件变化，提取执行规范，并用模拟记录检查 AI 是否跳过关键步骤。

**开发预览版** · macOS · Python 3.12 · CLI + Codex Skill

本地核心按需运行。版本监听需手动开启，默认空闲十分钟退出。AI 规则草案由当前对话模型生成。支持手动导入选定的 Codex 事件，默认不读取历史会话。

## 快速体验

在已安装 uv 的环境中运行以下命令，使用虚构库存数据体验规则模拟。

```bash
git clone https://github.com/QRZ666/AgentGuard.git
cd AgentGuard
uv venv --python 3.12
uv pip install -e .
source .venv/bin/activate
agentguard rules docs/examples/inventory --draft docs/examples/inventory-draft.json
```

第二个用例的总行数正确，却漏掉了一条记录并重复了另一条。预期结果为 FAIL，表示模拟检查发现了这处差异。

[开发进度](docs/ROADMAP.md)　[需求](docs/PRD.md)　[架构](docs/Architecture.md)　[首轮验证记录](docs/M1-check.md)

## 这次执行到底做了什么？

```bash
agentguard trace docs/examples/codex.jsonl
```

[虚构事件](docs/examples/codex.jsonl)里第一次命令失败，重试成功，随后助手声称已经发送。两次操作都有证据，但缺少独立交付回执。业务结论为 UNKNOWN，CLI 返回 3。参见[导入方法、证据边界与客户端实测](docs/client-evidence.md)。

## 改版后还能发现漏验吗？

```bash
agentguard policy demo
```

库存演示先插入注释，再删除“交付前校验”。原规则仍能发现跳步，还会指出总行数相同的结果中少了 A、多了 B。演示使用虚构数据，不修改你的任何项目。

通过 [规则审批与版本核对](docs/policy.md) 了解如何选择草案中的规则、在终端确认、导入脱敏记录和回查历史版本。

## 用 AI 生成语义规则

> $agentguard 根据我提供的业务规范生成可追溯的规则草案，模拟正反例，指出歧义和未覆盖范围。

模型在对话中理解条件和例外，本地程序检查草案并模拟逐行对账、比例条件和步骤顺序。草案默认未批准，不会改变正式验证结果。详见[使用说明与复测](docs/semantic-rules.md)。

```bash
agentguard rules docs/examples/inventory --draft docs/examples/inventory-draft.json
```

## 提取执行规范

在对话中说「$agentguard 提取指定目录的执行规范，按条件、动作、证据和待确认项整理」。也可以在终端运行以下命令，将路径换成目标目录。

```bash
agentguard extract /path/to/skill
agentguard extract /path/to/skill --json
agentguard extract /path/to/skill --text > checklist.md
```

只读根目录 UTF-8 SKILL.md（最多 512 KiB），跳过开头元数据、常规围栏代码、HTML 注释和行内删除线。默认输出重点候选，JSON 保留所有候选行、章节与步骤位置、语气、百分比、证据类别和已识别的条件动作。仅直接 CLI 的 --text 附原文，可能含敏感信息，请将报告保存在目标目录外。对话助手仅接收结构化线索。

提取依靠关键词和有限句式。公开版使用通用规则，私有匹配配置 local-patterns.json 不随仓库分发。可能遗漏跨行条件、引用文件、隐含流程，或误收示例和反例。input_id 只绑定入口文件字节。退出 0 表示提取完成，空结果也不表示没有要求。候选项由人复核后才能考虑接入验证器。

## 核验交付流程

> $agentguard 演示一下 AI 跳过校验和执行记录不完整时，判定有什么区别？

```bash
.venv/bin/agentguard verify --demo ok
.venv/bin/agentguard verify --demo changed
.venv/bin/agentguard verify --demo skipped
.venv/bin/agentguard verify --demo partial
.venv/bin/agentguard verify docs/examples/delivery.jsonl --out .local/replay-001
```

四个内存模拟用例分别返回 PASS、FAIL、FAIL、UNKNOWN。退出码依次为 0、2、2、3，输入错误返回 1。查看[校验后改写的示例报告](docs/examples/delivery.md)。

导入[JSONL 示例](docs/examples/delivery.jsonl)时默认来源未经核实，最终 UNKNOWN。逐项结果只表示对输入事件的条件推断。只有独立核实了采集来源、执行版本、工具覆盖和交付回执后，操作者才可在 CLI 用 --confirm-source 声明已经核实。程序无法代为鉴真。Skill 不暴露此开关。没有完整事件，单凭 AI 自述不能放行。

### delivery-v1 记录约定

一行一个 UTF-8 JSON 对象，每个文件只含一个串行任务，最多 4 MiB、10000 行。共同字段为 run_id、seq（从 1 递增）、kind。运行、快照和产物使用脱敏编号，只用英文字母、数字、点、下划线和短横线，最长 80 字符。缺口和截断会限制判断。重复序号、倒序、混合任务与未定义字段均拒绝。

| kind | 附加字段 | 采集者 |
| --- | --- | --- |
| start | snapshot | 任务启动时固定的目标版本 |
| validate | artifact、status（pass 或 fail）、sha256 | 独立校验器完成时记录其实际读取的内容 |
| publish | artifact、sha256 | 接收端确认收到的字节，不能用发布请求代替 |
| end | 无 | 采集器确认任务结束后写入 |

sha256 为 64 位小写十六进制字符串，缺失时填 null。V01 对每条发布回执找同一产物最近的校验，失败后重试不能抹去此前的违规交付。V02 检查本次任务是否至少发生一次交付。当前规则仅适用于必须交付的任务，未实现转人工分支、按业务对象检查完整性或直接解析任意 SKILL.md。记录中的 snapshot 为来源声明，程序不校验其真实性。

## 在 Codex 里让 AI 研判

> $agentguard 审计这个 Skill。它只应离线处理文件，请把与用途冲突的行为、可以解释的调用和缺少证据的事项分开，给出对应行号。

请指定目录，并说明允许的业务行为。终端 scan 提供本地静态证据，Codex 通过 Skill 结合用户提供的业务边界研判。命令本身不会调用大模型，AI 结论显示在对话中，不改写规则判定。当前传给宿主的上下文包括相对文件名、行号、操作类别、部分调用形式、文档关键词主题和位置。关键词不等于规范原文，未自动读取整份源码给模型，静态检查不包含执行记录。宿主可能使用云端模型。敏感项目请先核对允许分享的范围。

## 按需检查一个 Skill

> $agentguard 只读扫描这个项目的 skills/agentguard 目录，列出需要复核的行为与代码位置。

在项目根目录运行以下任一命令。无需登记或启动服务，结束即退出。

```bash
.venv/bin/agentguard scan skills/agentguard
.venv/bin/agentguard scan skills/agentguard --verbose
.venv/bin/agentguard scan skills/agentguard --json
.venv/bin/agentguard scan skills/agentguard --out .local/check-001
```

默认终端展示按目录分组的复核摘要。_legacy 与 docs 单列但仍参与判断。--verbose 显示全部证据，--json 保留结构化明细。删除线内的过时引用不参与缺失检查。最后一条要求新目录，写入 report.md 和 report.json，不覆盖旧结果。scan 退出码 0 表示未发现需复核项，3 表示需要复核，1 表示未完成。Skill 调用只读 JSON 入口，完成查询时由 verdict 表示复核状态。文件名和相对位置会提供给宿主模型，不返回源码、命令参数与 URL。不要把含敏感信息的路径发送给模型。

扫描只读取根目录 SKILL.md 和最多 512 KiB 的 UTF-8 Python 文件。检查常见 Markdown 本地链接、反引号标记的资源引用、open、部分 pathlib、requests、httpx、urllib 和进程调用，支持简单导入别名。排除规则沿用内置清单，不加载项目自定义的追踪规则。未分析的脚本类型、路径无法解析等情况需人工复核。未覆盖动态导入、复杂作用域、跨函数数据流、Shell 或依赖安全。静态发现不能证明行为实际发生或已获授权。

[自检报告](docs/examples/self-scan.md) 的两项命中对应读取 Python 解释器绑定、用 subprocess.run 运行本地核心。人工审查要核对绑定来源和调用参数，不能仅凭进程调用判定恶意。

## 在 Codex 里提问

本机已安装的用户可在下一轮直接尝试，演示在内存中生成三个虚构版本，不需要先追踪项目。

> $agentguard 演示库存 Skill 的三个快照。为什么首尾相同，中间仍有一次修改？

对已用 CLI 登记的项目，可以问：

- $agentguard 列出本地已登记项目。
- $agentguard 查看 inventory 最近的快照和批次。
- $agentguard 对比 inventory 的 S1 和 S2，只列文件变化。
- $agentguard 对比 inventory 已批准的基准和最新快照。

新机器先按下节创建环境，再从仓库根目录运行 `.venv/bin/python tools/install_skill.py`。安装器复制 [Skill](skills/agentguard/SKILL.md) 到 CODEX_HOME 下的 skills/agentguard，绑定本地 .venv，不覆盖已有目录。移动工程后需要更新安装副本的 scripts/python-path。更新仓库里的 Skill 指令后要同步安装副本。

Skill 和 CLI 共用只读查询。可用 `agentguard review diff --demo --from S1 --to S2 --text` 复核演示。默认只返回元数据、文件名和变更类型。真实项目的 --text 会把文本交给宿主模型，可能含秘密。未授权时不要使用。AGENTGUARD_HOME 必须与登记时相同，终端中临时导出的环境变量通常不会自动传给桌面应用。

只读助手不登记项目、不启动监听、不修改基准，无法追溯修改者、证明 AI 遵规或裁定文件安全。查询截至最后一次采集，未保存的变化不在结果中。

## 用虚构库存样例试一次

在仓库根目录打开终端。已配置的本机环境可以直接从激活命令开始。新环境先运行：

```bash
uv venv --python 3.12
uv pip install -e .
```

以下命令复制样例到临时目录，所有历史数据也写在该临时目录中。请在同一个终端执行。

```bash
source .venv/bin/activate
demo=$(mktemp -d)
export AGENTGUARD_HOME="$demo/state"
cp -R tests/fixtures/inventory "$demo/"
agentguard track "$demo/inventory" --yes
agentguard baseline set inventory S1 --yes
agentguard daemon start
code "$demo/inventory/SKILL.md"
```

将库存数量从 3 改成 4 并保存。查看历史，看到 S2 后再改回 3 保存。等待出现 S3。

```bash
agentguard history inventory
agentguard diff --project inventory --from S1 --to S2
agentguard diff --project inventory --baseline
agentguard status inventory
agentguard batches inventory
agentguard daemon stop
```

S1 到 S2 应显示一行修改，S1 到 S3 显示无差异。默认静默 30 秒后批次封存。停止服务会提前封存未结束的批次。重开终端时须重新指向相同的 AGENTGUARD_HOME，否则控制的是另一套数据。临时目录仅供演示。

## 按需监听

在开始编辑前运行 `agentguard daemon start`。默认连续 10 分钟没有捕获新版本时自动退出并封存批次。也可以在启动时指定 `agentguard daemon start --idle-seconds 1800` 改为半小时。参数仅在新进程启动时生效。正在运行时用 `agentguard daemon stop` 可提前停止。

自动退出后不会被文件变化唤醒。项目仍在册，历史仍可查。再次启动会补扫最终状态，无法补回暂停期间的中间改动。也可仅在需要时运行 `agentguard snapshot inventory`，无需启动服务。查询历史不会启动后台进程。

## 常用操作和约束

- 运行 `agentguard --help`。不带 --yes 的登记与基准设置会要求确认。首次登记可用 `--exclude 'private/*'` 追加按相对路径匹配的排除项，重复登记不修改原配置。
- `agentguard snapshot inventory` 手动采集一次。`agentguard daemon run` 在前台观察，Ctrl+C 结束。`agentguard untrack inventory` 停止该项目，保留历史。
- 默认数据区为 `~/Library/Application Support/AgentGuard/`。每个数据区有独立服务。原文以明文 BLOB 形式保存在 SQLite 中。默认过滤不能识别所有敏感信息，先用合成数据，不要提交数据库。跳过符号链接、多重硬链接、特殊文件及内置排除项。
- macOS 下通过 watchdog 订阅 FSEvents。收到通知后约 200 毫秒重新检查受影响项目，复用未变化文件的摘要。启动和监听期间每 5 分钟全量核对一次。极快的中间写入可能漏记；无法追溯修改者身份。重启后核对最终状态，标注采集缺口。单文件 16 MiB、合计 128 MiB、最多 10000 个条目、深度 32。
- 默认每项目唯一内容配额 512 MiB，变更入库时检查 30 天保留期，保护最新、已选基准及活动批次。过期版本只保留索引。配额计算不等同于数据库文件大小。`agentguard quota inventory 768` 调整上限。批次报告仅有文件级净变化。
- 已测试本地 CLI 和 Codex app-server 用户命令通道。运行代码的权限与当前用户相同，不提供系统级隔离。项目依赖 POSIX 文件描述符和锁，未支持 Windows。

## 回归测试

```bash
.venv/bin/python -m unittest discover -s tests -v
```

测试使用临时目录和独立服务。监听需要 watchdog。首次安装或从旧版升级请运行 uv pip install -e .，安装依赖可能需要联网。

## 开发检查

```bash
uv pip install -e '.[dev]'
make check
```

常规检查包含代码规范、格式与自动化测试。另可运行 `make check-codex`，在临时目录启动真实客户端进行本地联调，不调用模型。日志和测试材料请保存在仓库外或 .local 目录。
