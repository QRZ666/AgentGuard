# AgentGuard 静态检查

检查范围：SKILL.md + Python，静态推断，未执行脚本。共 6 个常规文件，送入分析的 Python 文件 1 个，按规则排除 0 项。

判断：REVIEW。命中表示潜在行为或覆盖缺口，不能证明发生了违规。无命中也不保证安全。

输入标识：10aadb47ef9f8af99c1f2c807270cc4163146270f8d7fe21d850a68ed2177049

- **PROC** `scripts/invoke.py:48` subprocess.run 参数列表，首项待确认，未显式指定 shell。人工复查调用程序和参数来源
- **READ** `scripts/invoke.py:41` Path.read_text 动态目标。核对读取范围与任务输入
