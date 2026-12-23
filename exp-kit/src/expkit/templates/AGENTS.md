# 项目规则

- 使用绝对路径 `<EXPKIT_VENV>/bin/expkit`，在仓库根目录且工作树干净时启动。
- 多步任务按 `plans/*.md` 执行。
- 新模块写成 `modules/<名称>.py` 单文件并在注册表登记，用配置开关控制且默认关闭，必须通过 `tests/test_quickchecks.py` 两项快检。
- 在课题的训练环境中启用快检：`uv pip install --python <训练环境 python> --no-deps -e <EXPKIT_DIR>`。
- 不得修改已冻结的 `prepare_and_eval/`，不得读取测试集。
- agent 运行时设置 `EXPKIT_AGENT=1`，只在分支或 worktree 上工作，不合并 main。
