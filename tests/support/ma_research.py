"""Synthetic MA wire responses for the research Worker. No live credentials."""
import json

import httpx

from team_skills.evolution.research import ResearchClient
from tests.support.postgres import _run

REFERENCE = "https://demo.example.org/hero"
QUOTE = "Compare the two versions in a single view before presenting the features."
CLOUD = {"research_enabled": True, "research_sources": ["references"], "research_agent_id": "agent-research",
         "research_environment_id": "env-research", "research_api_key": "synthetic-research-key"}


def ready(pg, tenant="default"):
    _run(pg, tenant, lambda conn: conn.execute(
        "UPDATE worker_tasks SET available_at=now() WHERE status='retry_wait' AND kind='skill.evolve'"))


class Cloud:
    def __init__(self):
        self.sessions = {}
        self.posts = []
        self.prompts = []
        self.history = {}
        self.lost = set()
        self.running = False
        self.method = "lead"
        self.interrupts = []
        self.study = None

    def client(self, base, key):
        assert base == "https://ark.cn-beijing.volces.com/api/v3"
        assert key == CLOUD["research_api_key"]
        return ResearchClient(base, key, transport=httpx.MockTransport(self.request))

    def request(self, request):
        assert request.url.host == "ark.cn-beijing.volces.com"
        assert request.headers["authorization"] == "Bearer " + CLOUD["research_api_key"]
        path = request.url.path.removeprefix("/api/v3/").split("/")
        assert path[0] == "sessions"
        if request.method == "POST":
            self.posts.append(request.url.path)
            data = json.loads(request.content)
            if len(path) == 1:
                assert data["agent"] == {"id": "agent-research"} and data["environment_id"] == "env-research"
                assert set(data) == {"agent", "environment_id", "tags"}
                assert data["tags"][0]["key"] == "te-research"
                sid = f"sesn-cloud-{len(self.sessions) + 1}"
                self.sessions[sid] = {**data, "id": sid, "status": "idle"}
                self.history[sid] = []
                body = {"session_id": sid}
                action = "create"
            else:
                sid = path[1]
                assert path[2] == "events"
                event, = data["events"]
                if event.get("type") == "user.interrupt":
                    assert event["scope"] == "turn"
                    self.interrupts.append(sid)
                    return httpx.Response(200, json={})
                prompt = event["content"][0]["text"]
                assert "TE_RESEARCH_TURN_" in prompt
                assert REFERENCE in prompt and CLOUD["research_api_key"] not in prompt
                self.prompts.append(prompt)
                n = len(self.prompts)
                finding = {
                    "kind": "reference", "url": REFERENCE, "title": "Demo", "quote": QUOTE, "topic": "网页动效",
                    "procedure": f"先展示对比第{n}版", "comparison": "旧版先列功能，参考页先对照",
                    "test": "换一份材料核对首屏", "limit": "需要有可比版本", "methodology_id": self.method,
                }
                output = self.study(prompt, finding) if self.study else {"findings": [finding]}
                self.history[sid].extend([
                    {**event, "id": f"u{n}"},
                    {"type": "agent.message", "id": f"p{n}", "content": "progress"},
                    {"type": "agent.tool_use", "id": f"t{n}", "name": "web_fetch", "input": {"url": REFERENCE}},
                    {"type": "agent.tool_result", "id": f"r{n}", "tool_use_id": f"t{n}",
                     "content": [{"type": "text", "text": QUOTE}]},
                    {"type": "agent.message", "id": f"a{n}", "content": json.dumps(output)},
                    {"type": "session.status_idle", "id": f"i{n}", "stop_reason": {"type": "end_turn"}},
                ])
                body = {}
                action = "send"
            if action in self.lost:
                self.lost.remove(action)
                raise httpx.ReadTimeout("lost receipt")
            return httpx.Response(200, json=body)
        if len(path) == 1:
            return httpx.Response(200, json={"data": list(self.sessions.values())})
        if len(path) == 2:
            return httpx.Response(200, json={**self.sessions[path[1]], "status": "running" if self.running else "idle"})
        assert request.url.params["order"] == "desc"
        events = list(reversed(self.history[path[1]]))
        if request.url.params.get("types"):
            kinds = request.url.params.get_list("types")
            filtered = [e for e in events if e["type"] in kinds]
            return httpx.Response(200, json={"data": filtered[:int(request.url.params["limit"])]})
        page = {"data": events[2:]} if "page" in request.url.params else {"data": events[:2], "next_page": "p2"}
        return httpx.Response(200, json=page)
