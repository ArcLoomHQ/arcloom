<p align="center"><img src="assets/arcloom.png" width="144" alt="ArcLoom"></p>

# ArcLoom

ArcLoom 是一个面向工具调用的 Python 运行内核。它为每次执行维护独立的状态、预算和事件，按依赖顺序装配插件，在运行结束时释放资源。需要 Python 3.9 或更高版本，运行时只依赖标准库。

## 最小运行

从仓库根目录执行 `python -m pip install .`。以下示例用一个本地工具验证两轮决策。

```python
from arcloom import Profile
from arcloom.contracts import Decision, Reply, Task, Tool, ToolCall, ToolSpec


class Lookup:
    name = "lookup@1"

    def decide(self, context):
        if not context.history:
            return Decision(ToolCall("read", {}))
        return Decision(Reply(context.history[-1].result["value"]))


tool = Tool(ToolSpec("read", "Read the value", ()), "1", lambda args, invocation: {"value": "ok"})
events = []
profile = Profile("local", Lookup(), (tool,))
result = profile.build(trace=events.append).run(Task("one", "Read the value"))
assert (result.answer, result.steps, result.tool_calls) == ("ok", 2, 1)
assert events[-1].run_id == result.run_id
```

## 集成

- `Harness.run(Task)` 返回 `RunResult`。模型和工具通过 [contracts.py](src/arcloom/contracts.py) 交换动作与观察。运行上限和预期失败有明确状态，意外组件异常记录后向调用方传播。
- 用 [Profile](src/arcloom/profiles.py) 注入模型、工具、存储、执行器、策略和循环。自定义工作流通过 `Run` 计数并发出事件，由调用方选择写入方式。
- 外部包在 `arcloom.plugins` 导出 [Plugin](src/arcloom/plugins.py) 实例，以带主版本的服务键声明依赖。装配时登记 `on_close` 清理资源。应用可在 `arcloom.profiles` 导出 Profile 或无参工厂。
- 用 `python -m unittest discover -s tests -v` 检查公共行为。扩展各自在独立仓库构建、安装及测试。
