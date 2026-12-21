import json
import subprocess
import sys
from collections import Counter
from html import escape


REPOSITORIES = """
query($login: String!, $endCursor: String) {
  user(login: $login) {
    repositories(first: 25, after: $endCursor, privacy: PUBLIC, ownerAffiliations: OWNER, isFork: false) {
      pageInfo { hasNextPage endCursor }
      nodes {
        name isArchived
        languages(first: 100) {
          pageInfo { hasNextPage }
          edges { size node { name color } }
        }
      }
    }
  }
}
"""

PULL_REQUESTS = """
query($login: String!, $endCursor: String) {
  user(login: $login) {
    pullRequests(first: 100, after: $endCursor, states: MERGED) {
      pageInfo { hasNextPage endCursor }
      nodes { id repository { nameWithOwner visibility owner { login } } }
    }
  }
}
"""


def nodes(login, query, connection):
    cursor = None
    while True:
        payload = {"query": query, "variables": {"login": login, "endCursor": cursor}}
        response = subprocess.check_output(
            ["gh", "api", "graphql", "--input", "-"], input=json.dumps(payload).encode()
        )
        data = json.loads(response)
        if data.get("errors"):
            raise RuntimeError("Incomplete GitHub response")
        page = data["data"]["user"][connection]
        yield from page["nodes"]
        if not page["pageInfo"]["hasNextPage"]:
            break
        next_cursor = page["pageInfo"]["endCursor"]
        if not next_cursor or next_cursor == cursor:
            raise RuntimeError("Incomplete pagination")
        cursor = next_cursor


def collect(login):
    sizes = Counter()
    colors = {}
    for repo in nodes(login, REPOSITORIES, "repositories"):
        if repo["isArchived"] or repo["name"].casefold() == login.casefold():
            continue
        languages = repo["languages"]
        if languages["pageInfo"]["hasNextPage"]:
            raise RuntimeError("Incomplete language data")
        for edge in languages["edges"]:
            name = edge["node"]["name"]
            sizes[name] += edge["size"]
            colors[name] = edge["node"]["color"] or "#92a4b6"
    projects = Counter()
    seen = set()
    for pull in nodes(login, PULL_REQUESTS, "pullRequests"):
        repo = pull["repository"]
        if not repo or repo["visibility"] != "PUBLIC" or repo["owner"]["login"].casefold() == login.casefold():
            continue
        if pull["id"] not in seen:
            projects[repo["nameWithOwner"]] += 1
            seen.add(pull["id"])
    if not sizes.total() or not projects:
        raise RuntimeError("No public data; keeping the previous card")
    return sizes, colors, projects


def card(sizes, colors, projects):
    names = sorted(sizes, key=lambda name: (-sizes[name], name))
    groups = [(name, sizes[name], colors[name]) for name in names[:5]]
    if len(names) > 5:
        groups.append(("其他", sum(sizes[name] for name in names[5:]), "#8b9caf"))
    bars, labels = [], []
    offset = 0
    for index, (name, size, color) in enumerate(groups):
        share = size / sizes.total()
        width = share * 472
        color = escape(color)
        bars.append(f'<rect x="{offset:.2f}" width="{width:.2f}" height="11" fill="{color}"/>')
        offset += width
        left = 322 + (index % 3) * 163
        baseline = 113 + (index // 3) * 32
        labels.append(f'<circle cx="{left}" cy="{baseline - 5}" r="5" fill="{color}"/>')
        label = escape(name)
        labels.append(f'<text x="{left + 11}" y="{baseline}">{label} <tspan class="muted">{share:.1%}</tspan></text>')
    return f'''<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 820 176" width="820" height="176" role="img">
  <title>外部公开仓库合并的 PR 与个人公开仓库语言分布</title>
  <style>
    text {{ font: 14px -apple-system, BlinkMacSystemFont, "Segoe UI", sans-serif; fill: #1f2937 }}
    .head {{ font-size: 17px; font-weight: 600 }} .number {{ font-size: 35px; font-weight: 600 }}
    .muted {{ fill: #576574 }} .line {{ stroke: #d1d9e0 }}
    @media (prefers-color-scheme: dark) {{ text {{ fill: #e6edf3 }} .muted {{ fill: #a6b4c3 }} .line {{ stroke: #394350 }} }}
  </style>
  <rect class="line" x="1" y="1" width="818" height="174" rx="12" fill="none"/>
  <path class="line" d="M286 27V149"/>
  <text class="head" x="28" y="40">开源贡献</text>
  <text class="number" x="28" y="99">{projects.total()}</text>
  <text class="number" x="161" y="99">{len(projects)}</text>
  <text class="muted" x="28" y="134">已合并 PR</text>
  <text class="muted" x="161" y="134">外部仓库</text>
  <text class="head" x="317" y="40">个人仓库语言分布</text>
  <g transform="translate(317 64)">
    <clipPath id="bar"><rect width="472" height="11" rx="5.5"/></clipPath>
    <g clip-path="url(#bar)">{''.join(bars)}</g>
  </g>
  {''.join(labels)}
</svg>'''


if __name__ == "__main__":
    sys.stdout.buffer.write((card(*collect(sys.argv[1])) + chr(10)).encode("utf-8"))
