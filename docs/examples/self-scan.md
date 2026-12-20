# AgentGuard 静态检查

检查范围：SKILL.md + Python，静态推断，未执行脚本。共 3 个常规文件，送入分析的 Python 文件 1 个，按规则排除 0 项。

判断：REVIEW。命中表示潜在行为或覆盖缺口，不能证明发生了违规。无命中也不保证安全。

输入标识：e6d073c8913025a77221ef61b344d0f4ec172d55bcfe9bd0b9ecee1292938cd1

- **READ** `scripts/invoke.py:10` Path.read_text 动态目标。核对读取范围与任务输入
- **PROC** `scripts/invoke.py:16` os.execv 进程调用或系统命令。人工复查调用程序和参数来源
