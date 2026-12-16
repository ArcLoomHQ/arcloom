<p align="center"><img src="assets/arcloom.png" width="144" alt="ArcLoom"></p>

# ArcLoom

运行 Python Agent 的标准库内核。它把模型、工具、执行策略和单次运行状态分开，统一记录预算与轨迹。

**Python 3.9+** · [版本 0.1.19](pyproject.toml) · [源码](src/) · [组件目录](https://github.com/ArcLoomHQ) · [Apache-2.0](LICENSE)

## 安装

内核运行时只依赖 Python 标准库。构建工具由 pip 按项目声明安装。

激活虚拟环境，在本仓库根目录执行。

```shell
python -m pip install .
```

## 快速开始

不需要模型或工具，直接用策略完成一次任务。将以下代码保存到临时目录下的 `demo.py`，用当前环境执行 `python demo.py`。

```python
from arcloom import Profile
from arcloom.contracts import Reply, Task

class Clean:
    name = "clean@1"
    def step(self, session, stage):
        return Reply(session.task.request.strip())

result = Profile("demo", strategy=Clean()).build().run(Task("one", "  hello  "))
print(result.answer, result.steps, result.tool_calls)
```

预期输出

```text
hello 0 0
```

## 使用说明

默认工具循环和明确声明批量能力的驱动支持 `ToolBatch`，每批最多 64 个带独立编号的调用。按返回次序逐个校验、扣费和执行，不能将多个写操作视为原子提交。没有声明批量能力的驱动在第一项执行前拒绝整批，保留错误码 `batch_requires_tool_loop`。具名工具结果使用 LinkedObservation，其中的原始参数属于私有运行状态。run_finished 的 stop_source 和 boundary 可定位停止来源和执行边界。

### 授权与调度提交

authorize 是可重复、无副作用的当前权限判断，模型和工具在调度前复查。`admit(call)` 单独负责在首次实际尝试前使用一次性批准，签名必须包含最终参数和资源版本。检查点恢复时应用应重新授权任务和历史数据。上下文策略可在 ContextPlan 返回 revalidate，宿主在 context_built 观察者执行完后调用它，撤权时结束为 context_revoked。

### 从 0.1.6 升级

- 每个根任务使用新的 `RunControl`。`cancel("requested", source="ui")` 是请求，`stopped.wait(timeout)` 等待根任务清理完成，`outcome` 读取最终状态。`pause()` 在下一处可保存的策略边界或默认工具循环边界交出 `paused` 与 checkpoint。恢复用新控制对象。运行结束无法再撤回业务操作。
- `ToolInvocation.check()` 可用于分段处理。`current_control()` 在本次执行的上下文中可读剩余秒数。自定义阻塞组件必须自行选择可中断的 I/O，不能从另一个线程安全地强停任意 Python 函数。
- `RunControl(authorize=callback)` 接受操作类型和实际对象，授权点为 model（模型名）、tool（最终 ToolCall）、delegate（子配置与任务）、resume（检查点），受管驱动另有 service（服务键）。授权由应用提供。可传入 select_tools(task, specs) 选择工具名子集，调用阶段仍会核实选择范围和最终参数。工具新字段 effect 可为 read、write、idempotent，普通 write 不自动重试。validate_input 和 validate_output 返回布尔值。`RunResult.effects` 中 acknowledged 表示收到回执，unknown 要复查业务存储。操作编号在一次逻辑调用的重试间保持不变。
- 新检查点包含格式号、组件指纹（可从 `host.fingerprint` 读取）、累计树用量与写入回执。旧版缺少可核验身份的检查点请先在原环境完成或显式迁移。模型、工具、策略和钩子变更必须更新公开名称或版本。运行开始前完成的外部数据变更由应用版本控制。
- `context_built` 和 `tool_started` 标记调度意图，观察者可在这时取消。执行前终止会留下 `tool_aborted(invoked=False)`。模型调用后的取消记录 `model_interrupted` 及已知用量。TreeLimits.tokens 在下一次请求前阻止继续花费，单次费用仍可能越过阈值，不能代替外部计费硬上限。

### 最小运行

从仓库根目录执行 `python -m pip install .`。以下流程用两个普通 Python 步骤完成任务。

```python
from arcloom import Profile, Stage
from arcloom.contracts import Reply, Task

class Normalize:
    name = "normalize@1"

    def step(self, session, stage):
        if stage.name == "start":
            return Stage("render", session.task.request.strip())
        return Reply(stage.data.upper())

profile = Profile("plain", strategy=Normalize())
result = profile.build().run(Task("one", "  ready  "))
assert result.answer == "READY"
assert (result.strategy_steps, result.steps, result.tool_calls) == (2, 0, 0)
```

`ExecutionStrategy.step(session, stage)` 从 `Stage("start")` 开始。返回另一个 `Stage` 继续执行，返回 `Reply` 时宿主执行结束检查。检查拒绝后，宿主写入反馈并重跑当前阶段。阶段名进入 Trace，`stage.data` 只在本次运行的阶段间传递。每一步应主动返回控制权。`Limits.strategy_steps` 默认允许 32 次调度，耗尽时返回 `strategy_step_limit`。

用 `session.decide(feedback=..., include_tools=False)` 可以单独向模型发送一次反馈并隐藏本轮的工具描述。`Limits.steps` 和结果里的 `steps` 保持模型请求计数。`session.call_tool` 负责独立的工具动作与重试预算。

也可以通过 Python 包的 `arcloom.strategies` 入口导出带 `name` 和 `step` 的策略实例，调用方用 `Profile("plain", strategy="入口名")` 选择。把可变的任务数据放在阶段中，因为同一个实例可能服务多次运行。

### 组合策略的调用契约

编排包可以调用 `session.step_child(child, stage, request=text, slot="second", history_start=offset)`。传入已装配的策略实例。每次只推进一个子步骤，返回 `Stage` 时由编排者保存它，下一轮继续。子策略使用同一个 `Run`，各层的 `step` 都扣一次调度额度，模型和工具计数也共享。

1. 进入子策略前记录 `offset = len(session.state.history)`。后续步骤沿用相同的偏移、请求和位置。偏移相对于当前父级的历史，越界会引发 `ValueError`。
2. 子策略看到的任务沿用原任务 ID 和指令，正文取自 `request`。模型上下文只包含当前偏移后的历史。根运行保留原始任务和全部证据。调用结束或抛出异常时恢复父级视图。
3. `Reply` 是交给编排者的中间结果。通常仅将 `completed` 的文本交给下游，`failed` 或 `needs_input` 直接返回。宿主只对顶层提交的答复执行结束检查。

`slot` 是可记录的位置标识。Trace 用 `path` 标明嵌套位置，`strategy_step` 记录策略版本和阶段名。子步骤同步执行，同一个 `Run` 由一个调用栈使用。共享的插件对象和外部资源仍由调用方管理访问范围。

### 等待和恢复

策略可返回 `Stage("confirm", data, wait_for="approved")`。宿主在调度该阶段前释放本轮资源，返回 `status="waiting"` 和 `result.checkpoint`。调用 `host.run(task, resume=result.checkpoint, event={"kind": "approved"})` 后，当前策略从 `confirm` 继续，通过 `session.event` 读取输入。新的运行 ID 由 `run_resumed.previous_run_id` 关联，历史和累计预算延续。

`host.run(task, on_checkpoint=save)` 在初次调度、每个顶层阶段边界和结束检查拒绝后，把 `Checkpoint` 交给同步保存函数。保存失败时异常向调用方传播。检查点包含原始任务、历史、下一阶段和已消费的额度。恢复时校验任务、配置名、策略名、预算上限与等待种类。应用负责来源校验、业务版本、存储、去重和副作用幂等。`ToolInvocation.operation_id` 可由外部执行器填入稳定的业务操作键。

`strategy=` 和声明 `step_checkpoints=True` 的循环（含内置 `ToolLoop`）按完整步骤保存检查点。其余 `loop=` 只在进入循环前保存一次，恢复时从该入口重跑。提供检查点回调后，Trace 事件的 `details.usage` 带累计用量，便于宿主在调用前持久化预算。普通调用沿用原有的执行路径，步骤内部的 Python 调用栈和连接由应用重建。

恢复时可以提供 `recover_tool(tool, arguments)`。该回调在工具钩子和参数检查通过后查询已确认的操作结果。返回历史结果会记录 `tool_recovered`，保留已扣额度并继续写入观察。返回 `None` 才按新动作扣费。应用应同时校验操作标识、工具版本和参数。

### 默认工具循环

只配置模型和工具时采用 `ToolLoop`。普通 `loop=` 继续使用 `run(session)` 协议，直接执行时 `strategy_steps` 为 0。宿主在交付前核对已装配的结束检查。`loop` 和 `strategy` 同时配置时将报错。也可从 `arcloom.loops` 导入 `ToolLoop`，将 `ToolLoop()` 作为普通的分步策略参与组合。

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

### 集成

`Profile(context_policy=...)` 可在所有 `before_model` 钩子完成之后为当前调用生成 `ContextPlan`。`prepare(context, model=..., run_id=...)` 返回最终视图和可记录的统计，原始状态交给运行时保存。`ContextOverflow` 会产生 `context_rejected`，运行状态为 `context_limit`，此次模型调用计数为 0。`context_built.details.budget` 为本地计算，`model_decided` 保留模型提供的实际用量。

`Context.messages` 接受历史轮次中的 `Message("user", text)` 和 `Message("assistant", text)`。`Context.references` 可携带结构化的摘要、偏好或固定版本引用。两者默认为空，当前任务的工具观察与纠正反馈仍在 `history`。应用可用 `before_model` 传入这些数据，`context_built` 只记录数量。

- `Harness.run(Task)` 返回 `RunResult`。模型和工具通过 [contracts.py](src/arcloom/contracts.py) 交换动作与观察。运行上限和预期失败有明确状态，意外组件异常记录后向调用方传播。
- 用 [Profile](src/arcloom/profiles.py) 选择[执行策略](src/arcloom/drivers/strategies.py)或[循环](src/arcloom/drivers/loops.py)，按需注入模型、工具、存储与执行器。自定义工作流通过 `Run` 计数并发出事件，由调用方选择写入方式。
- 外部包在 `arcloom.plugins` 导出 [Plugin](src/arcloom/extensions/plugins.py) 实例，以带主版本的服务键声明依赖。装配时登记 `on_close` 清理资源。应用可在 `arcloom.profiles` 导出 Profile 或无参工厂。
- 用 `python -m unittest discover -s tests -v` 检查公共行为。扩展各自在独立仓库构建、安装及测试。

### 执行边界（0.1.6）

- `Profile(access=ToolAccess(allow=["lookup"], deny=[]), ...)` 只暴露允许的工具。省略 allow 表示继承，空列表全部拒绝，deny 优先。调用前最后一个钩子完成后再次核对实际工具名。禁止的工具返回 tool_forbidden，未注册的名称仍是 unknown_tool。可信插件仍在同一解释器中运行。
- `host.run(task, control=RunControl(timeout=10, on_delta=callback))` 在边界检查取消和期限。可以从别的线程调用 control.cancel()。回调收到未经验证的原始模型内容，Trace 不写入片段。同步阻塞函数需要自行配置超时。异步入口见 [arcloom-async](https://github.com/ArcLoomHQ/arcloom-async)。
- 模型可提供 candidates(task) 和 retryable(error)。每次切换都重新执行上下文准备，按实际选择的渲染器核算，分别消耗模型步数。见 [arcloom-router](https://github.com/ArcLoomHQ/arcloom-router)。
- `Run.step_child` 推进一步策略，沿用本次运行。`Run.delegate(child_profile, task)` 创建独立运行。也可把 `Delegation(profile, make_task, project)` 用作工具处理器。make_task 接收参数和调用记录，project 将子结果裁成必要证据。默认只开放一层同步委派，根配置需显式 TreeLimits，子配置需显式 allow。max_depth 可提高深度，同一父链拒绝重复 Profile 名称。Run.delegate_many 按输入顺序返回结果，并发分支只允许显式声明 read 且 parallel_safe 的工具。父策略需把等待中的子检查点保存在阶段数据里，再显式传给 delegate 的 resume 与 event。由父调用方决定授权边界，新运行使用独立的状态和局部 Limits，整棵树共用控制信号和 TreeLimits。实际重试也扣工具总额。辅助摘要等域外调用另计。
- Trace 通过 run_started.parent_run_id 和 child_finished.child_run_id 关联。步骤和调用次数仍按本次运行统计，根结果的 tree_steps 和 tree_tool_calls 记录任务树累计用量。检查点新增两个累计值和 scope_key，不带组件身份的旧检查点需要先在原环境处理。权限和树额度变化时拒绝恢复。完整示例见 [馆藏包](https://github.com/ArcLoomHQ/arcloom-library)。

### 共享配额

通过 `RunControl(account=ledger.account(tenant, user, run))` 绑定可信身份。同一计费窗口共享一个 `arcloom.quota.Ledger`，三个层级各用 `Limit(tokens, cost, parallel, seconds)`。`rates` 按 `("model", model.name)`、`("summary", name)`、`("embedding", name)` 和 `("tool", tool_name)` 注册 `Rate(tokens=上界, per_token=整数单价, fixed=固定费用)`。未登记则拒绝，包括免费工具。并发限制针对正在执行的请求，委派工具占一个名额。

发送前同时预占三层余额，按回包归还差额，发送后用量不明保留整笔并累计 `unknown`。`account.report("tenant")`、`report("user")`、`report()` 分别核对三层，勿把父子报告重复相加。单价和上界由宿主根据服务契约明确给定。服务端超报时记录实际值并冻结后续请求。此实现只覆盖本进程的计费窗口，进程重启后需要外部账本。见[并发、结算和超报用例](tests/test_quota.py)。

### 工具目录与延迟加载

`arcloom.catalog.Catalog` 接受一组 `Entry(spec, version, open, effect)`。`catalog.page(visible, query, offset=0, limit=20)` 只在已经可见的描述里检索，返回名称元组和下一页偏移量。可把 `lambda task, specs: catalog.page(specs, task.request)[0]` 传给 `RunControl(select_tools=...)`。通过 `catalog.plugin()` 安装。`open(stack)` 在一次运行首次真正执行时才构造处理函数，资源用 `stack.callback(close)` 登记。入口仍逐次检查授权，加载失败会清理半成品。目录元数据常驻内存。[可运行示例](tests/test_catalog.py)

### 请求分段计时

`RunControl(queue_ms=...)` 接收宿主实际测得的排队毫秒数，未提供时留空。根运行开始事件保留该字段。结束事件的 `cleanup_ms` 记录本次退出资源栈所用时间。模型适配器可在每次决策中调用 `arcloom.control.record_transport`，将随机请求号、建连、首字节等待和读取时长写入当前模型事件。请求编号不包含任务与用户标识。各阶段与总时长存在包含关系，不要重复相加。

### 从 0.1.12 升级 · 执行驱动

保留 `Profile.build().run(Task)`、`loop=`、`strategy=` 和原导入路径。包根按需解析公开对象。仅导入 `arcloom.contracts` 不会加载执行器。该版发行包为 0.1.13，运行事件的宿主标记为 `arcloom@10`，插件 API 仍为 1。

在驱动类或实例上放置可选的 `driver_capabilities`。旧实现默认仅接收单个动作。下面是一个处理批次的策略。每个请求都经过 `session.call_tool`，按实际权限与剩余额度单独检查。

```python
from arcloom import DriverCapabilities, Stage
from arcloom.contracts import ToolBatch, ToolCall

class Ordered:
    name = "ordered@1"
    driver_capabilities = DriverCapabilities(tool_batches=True)

    def step(self, session, stage):
        action = session.decide()
        if isinstance(action, ToolBatch):
            for call in action.calls:
                session.call_tool(call)
            return Stage("observe")
        if isinstance(action, ToolCall):
            session.call_tool(action)
            return Stage("observe")
        return action
```

- `tool_batches=True` 表示驱动能处理有序批次，不授予额外工具权限。`step_child` 只在子步骤内切换能力，退出时恢复。模型动作被拒时，仅一条 `model_failed` 记录该次请求的用量。
- 受管 `strategy=` 始终分步执行。希望按阶段保存的自定义 `loop=` 需要同时实现 `run`、`step` 并声明 `step_checkpoints=True`。无检查点时执行 `run`，在每个可恢复阶段前调用 `session.loop_boundary(stage)` 协作暂停。传入 `on_checkpoint` 或 `resume` 时宿主改调 `step`。只有一个同名方法不会自动开启这项能力。
- `run_started` 新增 `tool_batches` 和 `checkpoint_mode`（`step` 或 `entry`）。`strategy_step.tool_batches` 显示当前步骤的能力。变更自定义驱动的能力会影响顶层检查点身份。子组件变更还需更新父组合版本。保留原环境和配方，核对依赖后重建装配锁。
- 已配置的结束检查对直接循环的返回值也生效。与受管策略不同，直接循环拒绝后返回 `failed` 和空答复，避免重跑副作用。循环可继续主动调用 `check_finish`。相同调度中未改变的答复及证据复用一次检查结论。再次调用模型、工具或子步骤，或更换答复后会重新检查。证据无法复制时保守复查。检查器应当无副作用。

参阅[第三方与嵌套驱动测试](tests/test_drivers.py)、[交付检查](tests/test_delivery.py)及[导入兼容性](tests/test_imports.py)。

### 从 0.1.13 升级 · 只接收数据的驱动

原有 `step(run, stage)` 仍可用。只需决定下一步的同步驱动可改写成 `advance(view)`，由 [Managed](src/arcloom/drivers/managed.py) 负责服务调用、等待与交付。下面把快速开始中的去空格操作交给一个宿主服务。

```python
from arcloom import Managed, Profile, RunControl
from arcloom.contracts import Task
from arcloom.managed import Service
from arcloom.ports import Call, Driver, Finish, Value

KEY = "text.trim@1"

def advance(view):
    if view.phase == "start":
        return Call(KEY, view.request, "ready")
    return Finish(view.previous.text)

def deliver(run, view, answer):
    return view.phase == "ready" and answer == run.task.request.strip()

driver = Driver("trim", "1", (KEY,), (), advance)
service = Service(KEY, lambda run, text: Value("clean", text.strip()))
strategy = Managed(driver, [service], scope="demo-user", policy="trim-v1", deliver=deliver)
control = RunControl(authorize=lambda kind, key: (kind, key) == ("service", KEY))
result = Profile("demo", strategy=strategy).build().run(Task("one", "  hello  "), control=control)
print(result.answer, result.strategy_steps, result.steps, result.tool_calls)
```

```text
hello 2 0 0
```

第一次调度发出 `Call`，第二次收到 `Value` 并提出 `Finish`。未授权会得到 `service_denied`。服务内部使用 `run.decide()`、`run.call_tool(...)` 时还要单独授权模型或工具，并照常计数。服务授权会多次复查，应保持无副作用。`deliver(run, view, answer)` 必须明确返回 `True`，否则以 `delivery_denied` 停止。配置的结束检查仍会执行。

- [驱动契约](src/arcloom/drivers/ports.py) 的 API 主版本是 1。可把模块中的 `Driver` 实例登记为 `[project.entry-points."arcloom.drivers"]` 下的 `trim = "my_package:driver"`，宿主可用 `Managed("trim", ...)` 选择已审核的入口。旧的 `arcloom.strategies` 仍提供完整策略。
- `View` 含 `request`、`phase`、`previous` 和 `signal`。默认请求为 `task.request`，可用 `project(task) -> str` 缩减。结果会进入检查点，敏感正文优先换成版本引用。每次 `advance` 使用空的 Python 上下文，无法从宿主继承 `current_control()`。同进程包仍能执行 Python 代码，只安装受信实现。
- 使用 `Wait(signal, then)` 时，驱动声明 `signals`，宿主提供 `allowed_signals` 和 `verify(run, origin, previous, signal)`。恢复需授权 `resume`。宿主要用可信记录核验原等待运行、任务与版本，只有核验通过的信号名会出现在唤醒那一步。匹配失败见 [恢复测试](tests/test_managed_resume.py)。
- `scope` 来自宿主确认的身份范围，`policy` 标记宿主规则版本。更改投影或核验逻辑时更新 `policy`，更改服务或驱动时更新各自版本。绑定摘要用于检查恢复兼容性，检查点仍需保存在可信存储中。参阅[授权与上下文测试](tests/test_managed.py)。

### 从 0.1.14 升级 · 跨业务复用宿主默认配置

多份 `Profile` 可以共用一组 [Defaults](src/arcloom/host.py)。`bind` 返回新的配置，只填入空着的 `context_builder`、`context_policy`、`executor` 和 `state_store`。原配置的显式选择始终优先。下例让两个业务共用一个记录工具名称的执行器。

```python
from arcloom import Profile
from arcloom.contracts import Reply, Task, Tool, ToolCall, ToolSpec
from arcloom.host import Defaults
from arcloom.services import LocalExecutor

class Logged(LocalExecutor):
    name = "logged@1"

    def invoke(self, tool, arguments, invocation):
        print("invoke", tool.spec.name)
        return super().invoke(tool, arguments, invocation)

class Read:
    name = "read@1"

    def step(self, run, stage):
        item = run.call_tool(ToolCall("lookup", {}))
        if item.failure:
            return Reply(item.failure.code, "failed")
        return Reply(item.result["ref"])

def app(name, ref):
    tool = Tool(ToolSpec("lookup", "", ()), "1", lambda args, inv: {"ref": ref}, effect="read")
    return Profile(name, strategy=Read(), tools=(tool,))

defaults = Defaults(executor=Logged())
for profile in (app("orders", "S-1"), app("policies", "TR-01@3")):
    result = defaults.bind(profile).build().run(Task(profile.name, "lookup"))
    print(profile.name, result.answer, result.steps, result.tool_calls)
```

```text
invoke lookup
orders S-1 0 1
invoke lookup
policies TR-01@3 0 1
```

- 在创建会话、工作进程或评测前调用 `bind`，把返回的配置交给调用方。共享实例应可重入，`state_store` 传入按运行创建存储的工厂。每个子配置也要独立绑定。默认配置不提供权限强制执行，强制规则应由应用核验并在最终调用时授权。
- 没有配置模型时仍可离线运行。选择路由时把已审核的路由器显式交给 `model=`。每次尝试独立构建上下文并计费。上下文钩子和策略提供的工具名称会与本次已注册且可见的集合取交集。需要新增工具时先用 `tools=` 或插件注册。
- `run_started.harness` 现为 `arcloom@11`。原有策略、`arcloom.quota.reserve`、工具目录、旧组件类型路径和 `Profile.build().run(Task)` 保持可用。组件的实际实现及版本参与指纹，修改后需重建装配锁并复核兼容性。默认组件仍随一个标准库内核 wheel 分发。
- 参阅[装配测试](tests/test_host.py)、[路由与执行回归](tests/test_adapters.py)和[外部计费测试](tests/test_external_account.py)。

### 从 0.1.15 升级 · 运行时对象的生命周期

`Profile.build().run(Task)` 和 `RunControl` 原有参数保持可用。宿主事件标记为 `arcloom@12`，插件 API 仍为 1。更新装配锁前先保存原环境和在途任务。

**组件归属。** `Profile` 在创建时固定工具、扩展、结束检查与插件的集合。显式传入的组件实例仍由调用方管理，可复用对象需要支持并发。需要每次创建的顶层策略可用 [`StrategyFactory`](src/arcloom/host.py)。工厂返回的名称与驱动能力必须符合声明。把版本写进名称。恢复时会创建新实例，可恢复进度应放在 `Stage` 或 `State`。

```python
from arcloom import Profile
from arcloom.contracts import Reply, Task
from arcloom.host import StrategyFactory


class Counter:
    name = "count@1"

    def __init__(self):
        self.count = 0

    def step(self, run, stage):
        self.count += 1
        return Reply(str(self.count))


host = Profile("local", strategy=StrategyFactory(Counter.name, Counter)).build()
print([host.run(Task(key, "count")).answer for key in ("a", "b")])
```

两次都从 1 开始，输出 `['1', '1']`。改成 `strategy=Counter()` 将共享同一个实例，输出 `['1', '2']`。

- **执行与预算。** [`Run`](src/arcloom/execution/run.py)协调策略与交付。每个根任务独占一个控制对象直到清理结束，重叠使用会在装配前抛出 `ValueError`。委派共享根信号和树预算。[局部计数](src/arcloom/control/budget.py)、[整树用量](src/arcloom/control/budget.py)与计费窗口各自维护。[Trace 接收方](src/arcloom/observability/trace.py)同步执行，使用独立于预算的锁。慢回调仍会延迟事件交付。
- **工具选择。** [子策略按路径保存选择](src/arcloom/execution/dispatch.py)，相同子步骤沿用相同 `slot`。模型请求后的工具选择与最终授权分别核对。无模型的直接调用仍须配置 `ToolAccess` 和适用的 `authorize`。实际模型请求与工具重试见 [model_calls.py](src/arcloom/calls/model_calls.py) 和 [tool_calls.py](src/arcloom/calls/tool_calls.py)。
- **恢复。** 配套使用 `arcloom-durable 0.1.6`。未配置选择器的版本 2 检查点保留旧编码。带 `tool_selections` 的检查点要求新内核和当前选择器，空集合仍表示没有工具。已发生模型调用但缺少原选择记录的旧任务，若启用选择器会被拒绝。需在原环境收尾，或由宿主确认副作用后重新发起。不能删除限制字段降级。检查点中的自定义数据必须支持独立复制，持久化时还需支持相应编解码器。
- **插件。** 在 `setup` 内取得已声明服务，登记清理。原先延迟调用 `require` 的插件仍可在本次运行和清理期间使用它。全部清理完成后，再查询会抛出 `RuntimeError`。已发放句柄的关闭由提供方负责。

### 从 0.1.16 升级 · 按职责查找文件

应用仍可使用 `from arcloom import Harness, Run, RunControl, TreeLimits` 和 `Profile.build().run(Task)`。旧的 `arcloom.runtime.Run`、`arcloom.runtime.valid_arguments`、`arcloom.control.TreeLimits` 与 `arcloom.control.record_transport` 继续指向相同实现。宿主事件标记仍为 `arcloom@12`。重建依赖锁前保留旧环境。

| 想改变的行为 | 从哪里读起 |
| --- | --- |
| 选择组件、验证恢复条件、清理根任务 | [runtime.py](src/arcloom/runtime.py) 中的 `Harness` |
| 让一次执行调用模型或工具 | [execution/run.py](src/arcloom/execution/run.py) 中的 `Run`，再沿 [model_calls.py](src/arcloom/calls/model_calls.py) 或 [tool_calls.py](src/arcloom/calls/tool_calls.py) 查看调用顺序 |
| 控制嵌套步骤、等待与暂停 | [dispatch.py](src/arcloom/execution/dispatch.py) 中的 `Frame`、`ToolSelections` 和 `Scheduler` |
| 复用一次交付检查结果 | [delivery.py](src/arcloom/execution/delivery.py) 中的 `Delivery` |
| 区分取消、计数和传输计时 | [control.py](src/arcloom/control/control.py)、[budget.py](src/arcloom/control/budget.py) 和 [timing.py](src/arcloom/observability/timing.py) |

每个文件围绕一种需要一起修改的行为组织。新增供应商时，优先在适配器中实现。修改底层机制时，用[导入测试](tests/test_imports.py)确认单独导入它不会加载宿主。

若扩展按 `__module__` 存储类型名称，`Run` 的定义位置已移至 `arcloom.execution`，`TreeLimits` 移至 `arcloom.budget`，`RunStopped` 移至 `arcloom.signals`。自定义类型标签要单独核对。内置 `Checkpoint` 与 `Stage` 的声明路径未变。原有私有文件 `_adapters.py` 已拆入表中的模块，第三方请使用公开入口。

### 从 0.1.17 升级 · 按能力查找复用代码

0.1.18 移除了内核的 `arcloom.shared` 内部路径。应用继续从 `arcloom.services` 导入 `Extension`，从 `arcloom.quota` 导入 `reserve`，从 `arcloom.control` 导入 `record_transport`。事件标记仍为 `arcloom@12`，插件 API 和内置检查点类型标签保持不变。若曾直接引用下列内部路径，更新导入并重建装配锁。

从旧工作区安装时，检查 `build/lib/arcloom` 是否还保留上版源码。旧构建目录中的文件可能被一并打进新版 wheel，即便安装目标是新虚拟环境。推荐用干净检出的源码构建。需要复用工作区时，先把原 `build/lib` 备份到构建目录之外，再重新构建安装。用 `python -m pip show -f arcloom` 核对清单，确认有 `admission.py`、`hooks.py`、`timing.py`，且没有旧的 `arcloom/shared/` 或 `arcloom/_adapters.py`。

| 旧内部路径 | 当前实现和依赖方向 |
| --- | --- |
| `shared.admission` | [admission.py](src/arcloom/billing/admission.py) 从 [signals.py](src/arcloom/control/signals.py) 读取活动信号。预留协议可单独使用，内置账本 `quota` 依赖这份协议。 |
| `shared.attempts.AttemptLog` | [trace.py](src/arcloom/observability/trace.py) 维护单次尝试的事件信息。 |
| `shared.attempts` 的 `elapsed_ms`、`measure_attempt`、`record_transport` | [timing.py](src/arcloom/observability/timing.py) 管理耗时和传输阶段记录。旧的 `control.measure_attempt` 和 `control.record_transport` 继续可用。 |
| `shared.extensions.extend` | [hooks.py](src/arcloom/extensions/hooks.py) 按登记顺序执行钩子。工具请求被拒绝时，`prepare_tool` 返回最后一次成功改写的调用和拒绝原因。 |

新增能力时，先确认谁定义规则、谁持有状态、谁验证失败路径。两个调用方复用一条规则时，直接调用负责这条规则的模块。只有一组职责清楚、需要独立维护的模块才建立子包。用[独立导入测试](tests/test_imports.py)核对底层能力不会带入宿主和账本，用[钩子测试](tests/test_hooks.py)检查顺序与提前停止。

### 从 0.1.18 升级 · 七个能力子包

根目录保留包入口、`Harness`、宿主默认值、`Profile`、数据契约和服务契约。其余代码按共同维护的行为分组。子包的 `__init__.py` 声明按需加载的入口。导入一个契约不会主动装配其余驱动或读取外部服务。

| 子包 | 负责的变化与建议入口 | 依赖边界 |
| --- | --- | --- |
| [execution](src/arcloom/execution/) | `Run`、`Scheduler`、`Delivery`，单次执行、阶段推进、快照和答复检查 | 通过已装配的组件执行，不能发明领域规则或反向装配宿主 |
| [drivers](src/arcloom/drivers/) | `Stage`、`ToolLoop`、`Managed`、`Driver`，策略、驱动声明和受管调用 | 按运行契约推进，所需服务由宿主授权 |
| [calls](src/arcloom/calls/) | `request_model`、`execute_tool`，每次请求、尝试、重试与用量 | 调用准入、钩子和计时接口，供应商实现仍在独立包 |
| [control](src/arcloom/control/) | `RunControl`、`TreeLimits`，信号、操作许可和运行预算 | 可读取计时数据，不负责创建账本或业务授权规则 |
| [billing](src/arcloom/billing/) | `reserve`、`Ledger`，预留与结算 | 只从信号取得活动账户，基础预留路径可独立于账本导入 |
| [extensions](src/arcloom/extensions/) | `Plugin`、`PluginContext`、`Catalog`，发现、装配、钩子和工具目录 | 依赖数据与服务契约，不能反向启动运行循环 |
| [observability](src/arcloom/observability/) | `TraceEvent`、`record_transport`，事件、尝试信息和耗时 | 独立记录和投递，不做调用批准及预算决策 |

应用可继续调用 `from arcloom import Profile, Stage` 和 `Profile.build().run(Task)`。新代码也可以使用 `from arcloom.drivers import Stage, ToolLoop`、`from arcloom.extensions import Plugin` 或 `from arcloom.billing import reserve`。入口组 `arcloom.plugins`、`arcloom.strategies` 和 `arcloom.drivers` 的名称保持不变。

[包入口](src/arcloom/__init__.py)为 19 个旧模块名提供兼容映射。导入包时会在 Python 的 `sys.meta_path` 末尾登记一个查找器。它只匹配本包原有的直属模块，返回同一个实现对象。`arcloom.control`、`arcloom.execution` 和 `arcloom.drivers` 则由同名子包提供入口。新旧路径的信号、类、钩子和计时记录不会各建一份。`Stage`、默认循环、受管驱动和可登记的数据类型保留原有持久化名称。[兼容性测试](tests/test_layout_compatibility.py)

**升级时使用干净的构建目录。** 旧工作区若有 `build/lib`，先备份到构建目录之外再安装。核对 `python -m pip show -f arcloom`，应看到 `arcloom/drivers/strategies.py`、`arcloom/execution/run.py`，不应再有平铺的 `arcloom/strategies.py` 和 `arcloom/execution.py`。旧文件会遮蔽兼容入口。保留旧环境以便回退，在新环境重新生成装配锁。宿主事件标记仍为 `arcloom@12`，插件 API 仍为 1。

**新增模块。** 优先扩展上表已有能力。每个子包保持单一主题，跨包只调用公开接口。新增目录前先说明调用方、允许的依赖和独立测试，避免空目录、按类建包和无关转发层。通常只需要包、子包和模块这两到三层。通过[独立导入测试](tests/test_imports.py)分别检查根入口、子包和新旧模块路径。

## 测试与验证

在仓库根目录运行[测试用例](tests/)。

```shell
python -m unittest discover -s tests -v
```

上面的快速示例和回归测试不需要远程模型凭据。提交问题时请附上 Python 版本、最小输入和预期结果，并删去本地凭据与用户数据。

## 许可证

本项目采用 [Apache License 2.0](LICENSE)，SPDX 标识为 `Apache-2.0`。
