from uuid import uuid4

from .contracts import (
    Context, Failure, Limits, Observation, Reply, RunResult, State, Tool, ToolCall, ToolInvocation,
)


def valid_arguments(tool: Tool, call: ToolCall) -> bool:
    declared = {argument.name: argument for argument in tool.spec.arguments}
    if call.arguments.keys() - declared.keys():
        return False
    for name, argument in declared.items():
        if name not in call.arguments:
            if argument.required:
                return False
        elif type(call.arguments[name]) is not argument.type:
            return False
    return True


def call_tool(tools, call, invocation):
    tool = tools.get(call.name)
    if tool is None:
        return Observation(call.name, failure=Failure("unknown_tool")), 0
    if not valid_arguments(tool, call):
        return Observation(call.name, failure=Failure("invalid_arguments")), 0
    result = tool.execute(call.arguments, invocation)
    return Observation(call.name, result=result), 1


class Harness:
    def __init__(self, model, tools, *, limits=Limits()):
        self.model = model
        self.tools = {tool.spec.name: tool for tool in tools}
        if len(self.tools) != len(tools):
            raise ValueError("Tool names must be unique within a harness.")
        self.specs = tuple(tool.spec for tool in tools)
        self.limits = limits

    def run(self, task):
        run_id = uuid4().hex
        state = State(task)
        calls = 0
        for step in range(1, self.limits.steps + 1):
            context = Context(task, state.history, self.specs)
            action = self.model.decide(context).action
            if isinstance(action, Reply):
                return RunResult(run_id, action.status, state, step, calls, action.text)
            if not isinstance(action, ToolCall):
                return RunResult(run_id, "model_error", state, step, calls)
            invocation = ToolInvocation(run_id, step, 1)
            observation, count = call_tool(self.tools, action, invocation)
            calls += count
            state = State(task, state.history + (observation,))
        return RunResult(run_id, "step_limit", state, self.limits.steps, calls)
