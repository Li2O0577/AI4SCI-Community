"use strict";

const t = I18n.msg;

// A transient stylesheet failure must not poison the cached JavaScript module.
let styleReady;
export async function loadResearchDiagram() {
  if (!styleReady) styleReady = new Promise((resolve, reject) => {
    const link = document.createElement("link");
    link.rel = "stylesheet";
    link.href = "/research-map.css";
    link.onload = resolve;
    link.onerror = () => {
      link.remove();
      styleReady = null;
      reject(I18n.error(t("研究图样式读取失败，请重试。", "Could not load the graph stylesheet. Please retry.")));
    };
    document.head.append(link);
  });
  await styleReady;
  return researchDiagram;
}

let researchMapSequence = 0;

// Render an approved plan or its public projection. All actions are supplied by the host page.
export function researchDiagram({nodes, premises = [], materials = [], problems = [], stages = new Map(), actions = {}}) {
  const types = {
    problem: t("研究问题", "Research question"),
    route: t("候选路线", "Candidate route"),
    package: t("工作包", "Work package"),
    task: t("科研任务", "Research task"),
    milestone: t("里程碑", "Milestone"),
    claim: t("科研成果", "Research result"),
  };
  const states = {
    open: t("开放", "Open"),
    partial: t("局部进展", "Partial progress"),
    resolved: t("已确认解决", "Resolved"),
    reopened: t("重新开放", "Reopened"),
    needs_review: t("待复核", "Needs reassessment"),
    published: t("已发布", "Published"),
    ready: t("可领取", "Available to claim"),
    blocked: t("暂不可领取", "Currently unavailable"),
    closed: t("已关闭", "Closed"),
    retired: t("已停用", "Retired"),
    running: t("进行中", "In progress"),
    submitted: t("已提交", "Submitted"),
    awaiting_validation: t("待验证", "Awaiting verification"),
    awaiting_review: t("待审阅", "Awaiting review"),
    check_attention: t("验证需处理", "Verification needs attention"),
    awaiting_merge_observation: t("待合并", "Awaiting merge"),
    adopted: t("已采纳", "Adopted"),
    merged: t("已合入", "Merged"),
    rejected: t("已拒绝", "Rejected"),
    not_published: t("当前决定未公开", "Current decision not published"),
    oppose: t("反对", "Oppose"),
    support: t("支持", "Support"),
    revise: t("待补件", "Changes requested"),
    deferred: t("暂缓", "Deferred"),
    adoption_retracted: t("采纳已撤回", "Adoption withdrawn"),
    historical: t("历史版本", "Historical version"),
  };
  const conditions = {
    submitted: t("材料已提交", "Materials submitted"),
    verified: t("独立验证通过", "Independent verification passed"),
    adopted: t("专家已采纳", "Adopted by expert"),
    merged: t("材料已合入", "Materials merged"),
  };
  const relations = {
    hierarchy: t("组织层级", "Hierarchy"),
    material: t("执行材料依赖", "Material dependency"),
    premise: t("科学前提", "Scientific prerequisite"),
  };
  const element = (tag, text, cls) => {
    const item = document.createElement(tag);
    if (text != null) I18n.text(item, text);
    if (cls) item.className = cls;
    return item;
  };
  const graphic = (tag, attributes, value) => {
    const item = document.createElementNS("http://www.w3.org/2000/svg", tag);
    for (const [k, v] of Object.entries(attributes)) I18n.attr(item, k, v);
    if (value != null) I18n.text(item, value);
    return item;
  };
  const button = (label, fn) => {
    const item = element("button", label);
    item.type = "button";
    item.onclick = fn;
    return item;
  };
  const wrap = element("div", null, "route-map");
  if (!nodes.length) {
    wrap.append(element("p", t("当前视图没有可展示的已批准研究节点。", "There are no approved research nodes in this view.")));
    return wrap;
  }
  const outcomes = new Map(problems.map(p => [p.node, p]));
  const items = new Map(nodes.map(n => [n.key, n]));
  const edges = [];
  const children = new Map();
  for (const n of nodes) {
    if (items.has(n.parent)) {
      if (!children.has(n.parent)) children.set(n.parent, []);
      children.get(n.parent).push(n.key);
      edges.push({from:n.parent, to:n.key, kind:"hierarchy"});
    }
    for (const src of n.depends_on || []) {
      if (!items.has(src)) continue;
      const rule = n.handoffs?.[src];
      const label = I18n.join([conditions[rule?.condition || "submitted"], ...(rule?.files || [])]);
      edges.push({from:src, to:n.key, kind:"material", label});
    }
  }
  for (const p of premises) {
    if (!items.has(p.target)) continue;
    // Plan keys cannot contain a slash. A referenced claim outside this plan has its own node.
    const source = p.source ?? "claim/" + p.claim;
    if (!items.has(source)) items.set(source, {key:source, type:"claim", title:p.title, claim:p.claim});
    edges.push({from:source, to:p.target, kind:"premise", label:p.title});
  }
  for (const material of materials) {
    if (!items.has(material.target)) continue;
    const source = material.source ?? "revision/" + material.revision;
    if (!items.has(source)) items.set(source, {key:source, type:"task", title:material.title, revision:material.revision});
    edges.push({from:source, to:material.target, kind:"material", label:t("任务版本固定的输入材料", "Input fixed by the task version")});
  }
  const labels = new Map(), titleCounts = new Map(), labelCounts = new Map();
  for (const {title} of items.values()) titleCounts.set(title, (titleCounts.get(title) || 0) + 1);
  for (const n of items.values()) {
    const label = titleCounts.get(n.title) > 1 ? n.title + " · " + (items.get(n.parent)?.title || n.key) : n.title;
    labels.set(n.key, label);
    labelCounts.set(label, (labelCounts.get(label) || 0) + 1);
  }
  // Siblings can also share a title. Their approved plan keys distinguish them.
  for (const [key, label] of labels) if (labelCounts.get(label) > 1) labels.set(key, label + " · " + key);
  const stateOf = n => outcomes.get(n.key)?.state || stages.get(n.revision) || "";
  function option(label, value) {
    const item = element("option", label);
    item.value = value;
    return item;
  }
  const toolbar = element("div", null, "map-tools");
  const filter = element("select");
  I18n.attr(filter, "aria-label", t("筛选研究节点状态", "Filter research nodes by status"));
  filter.add(option(t("全部状态", "All statuses"), ""));
  for (const state of new Set([...items.values()].map(stateOf).filter(Boolean))) {
    filter.add(option(states[state] || state, state));
  }
  const search = element("input");
  search.type = "search";
  I18n.attr(search, "placeholder", t("查找研究节点", "Find a research node"));
  I18n.attr(search, "aria-label", t("查找研究节点", "Find a research node"));
  const chooser = element("select");
  I18n.attr(chooser, "aria-label", t("选择研究节点", "Select a research node"));
  const viewport = element("div", null, "map-viewport");
  viewport.tabIndex = -1;
  const hint = element("p", t("可按节点名称或上级名称查找。图中用 ↑ ↓ 选择节点，Home / End 跳到首末节点，Tab 离开图。", "Search by node or parent name. Use ↑ and ↓ to select nodes, Home and End for the first or last node, and Tab to leave the graph."), "map-hint");
  hint.id = "map-hint-" + (++researchMapSequence);
  const svg = graphic("svg", {class:"research-tree", role:"group", "aria-label":t("交互式研究依赖图", "Interactive research dependency graph"), "aria-describedby":hint.id});
  const info = element("div", null, "map-detail");
  info.setAttribute("aria-live", "polite");
  const legend = element("ul", null, "map-legend");
  for (const [k, name] of Object.entries(relations)) legend.append(element("li", name, "relation-" + k));
  const zoomText = element("output");
  I18n.attr(zoomText, "aria-label", t("研究图缩放比例", "Graph zoom level"));
  let selected = null, scale = 1, width = 0, height = 0, positions = new Map();
  let visibleOrder = [];
  const nodeButtons = new Map();
  const folded = new Set();
  const nodeWidth = 172, nodeHeight = 62, column = 222, row = 90, margin = 20;
  function zoom(value) {
    const previous = scale;
    // A legal 512-node map can be much taller or wider than a phone viewport.
    const minimum = viewport.clientWidth && viewport.clientHeight
      ? Math.min(0.15, viewport.clientWidth / width, viewport.clientHeight / height) : 0.15;
    scale = Math.min(2.5, Math.max(minimum, value));
    const cx = viewport.scrollLeft + viewport.clientWidth / 2, cy = viewport.scrollTop + viewport.clientHeight / 2;
    svg.setAttribute("width", Math.ceil(width * scale));
    svg.setAttribute("height", Math.ceil(height * scale));
    viewport.scrollLeft = cx * scale / previous - viewport.clientWidth / 2;
    viewport.scrollTop = cy * scale / previous - viewport.clientHeight / 2;
    zoomText.value = (scale < 0.1 ? (scale * 100).toFixed(1) : Math.round(scale * 100)) + "%";
  }
  toolbar.append(filter, search, chooser, button(t("缩小", "Zoom out"), () => zoom(scale / 1.25)), zoomText,
    button(t("放大", "Zoom in"), () => zoom(scale * 1.25)), button(t("适应视图", "Fit to view"), () => {
      zoom(Math.min(viewport.clientWidth / width, viewport.clientHeight / height, 1.4));
    }));
  viewport.append(svg);
  wrap.append(toolbar, hint, legend, viewport, info);
  function showDetails() {
    info.replaceChildren();
    if (!selected || !positions.has(selected)) {
      info.append(element("p", t("选择节点查看研究状态、依赖与可用操作。", "Select a node to see its status, dependencies and available actions.")));
      return;
    }
    const n = items.get(selected), outcome = outcomes.get(selected);
    const title = element("h3", n.title);
    info.append(title, element("p", I18n.join([types[n.type], states[stateOf(n)] || stateOf(n)].filter(Boolean))));
    if (n.summary) info.append(element("p", n.summary));
    if (outcome?.summary) info.append(element("p", outcome.summary));
    if (outcome?.gaps?.length) {
      info.append(element("h4", t("剩余缺口", "Open questions")));
      const gaps = element("ul");
      for (const gap of outcome.gaps) gaps.append(element("li", gap));
      info.append(gaps);
    }
    if (outcome?.sources?.length) {
      info.append(element("h4", t("整合时采纳的成果", "Results adopted in synthesis")));
      const list = element("ul");
      for (const s of outcome.sources) {
        const li = element("li");
        if (actions.result) li.append(actions.result(s.claim, s.title || t("查看固定成果", "View pinned result")));
        else li.append(document.createTextNode(s.title || s.claim));
        list.append(li);
      }
      info.append(list);
    }
    const connections = edges.filter(e => e.from === selected || e.to === selected);
    if (connections.length) {
      const links = element("ul");
      for (const e of connections) {
        const outgoing = e.from === selected, other = items.get(outgoing ? e.to : e.from);
        const direction = outgoing ? t("下游", "Downstream") : t("上游", "Upstream");
        links.append(element("li", I18n.join([relations[e.kind], direction, other.title, e.label].filter(Boolean))));
      }
      info.append(links);
    }
    const controls = element("div", null, "map-tools");
    if (children.has(selected)) controls.append(button(folded.has(selected) ? t("展开子节点", "Expand children") : t("折叠子节点", "Collapse children"), () => {
      if (folded.has(selected)) folded.delete(selected); else folded.add(selected);
      draw();
      info.querySelector("button").focus();
    }));
    if (n.revision && actions.task) controls.append(actions.task(n.revision));
    if (n.claim && actions.result) controls.append(actions.result(n.claim, t("查看成果", "View result")));
    if (actions.edit && !n.key.includes("/")) controls.append(button(t("修改此节点", "Edit this node"), () => actions.edit(n.key)));
    info.append(controls);
  }
  const definitions = graphic("defs", {});
  const clipId = "map-card-text-" + researchMapSequence;
  const clip = graphic("clipPath", {id:clipId});
  clip.append(graphic("rect", {x:10, y:0, width:nodeWidth - 20, height:nodeHeight}));
  definitions.append(clip);
  const markerPrefix = "route-arrow-" + researchMapSequence + "-";
  for (const k of Object.keys(relations)) {
    const marker = graphic("marker", {id:markerPrefix+k, viewBox:"0 0 10 10", refX:9, refY:5,
      markerWidth:6, markerHeight:6, orient:"auto-start-reverse"});
    marker.append(graphic("path", {d:"M 0 0 L 10 5 L 0 10 z", class:"arrow-" + k}));
    definitions.append(marker);
  }
  function updateChoices() {
    const query = search.value.trim().toLocaleLowerCase();
    const keys = query ? [...items.keys()].filter(key => {
      const n = items.get(key);
      return (!filter.value || stateOf(n) === filter.value) &&
        [labels.get(key), items.get(n.parent)?.title].some(text => text?.toLocaleLowerCase().includes(query));
    }) : visibleOrder;
    chooser.replaceChildren(option(keys.length ? t("选择节点…", "Choose a node…") : t("没有匹配的节点", "No matching nodes"), ""),
      ...keys.map(key => option(labels.get(key), key)));
    chooser.value = keys.includes(selected) ? selected : "";
  }
  function select(key, scroll) {
    nodeButtons.get(selected)?.setAttribute("aria-pressed", "false");
    nodeButtons.get(selected || visibleOrder[0])?.setAttribute("tabindex", "-1");
    selected = key || null;
    chooser.value = selected || "";
    nodeButtons.get(selected)?.setAttribute("aria-pressed", "true");
    nodeButtons.get(selected || visibleOrder[0])?.setAttribute("tabindex", "0");
    if (scroll && positions.has(selected)) {
      if (scale < 0.5) zoom(1);
      const {x, y} = positions.get(selected);
      viewport.scrollLeft = (x + nodeWidth / 2) * scale - viewport.clientWidth / 2;
      viewport.scrollTop = (y + nodeHeight / 2) * scale - viewport.clientHeight / 2;
    }
    showDetails();
  }
  function draw() {
    // Rank by approved containment; filtering removes unmatched nodes but keeps matching descendants.
    const positionsNew = new Map();
    visibleOrder = [];
    let next = 0, deepest = 0;
    function layout(key, depth) {
      const item = items.get(key), included = !filter.value || stateOf(item) === filter.value;
      if (included) visibleOrder.push(key);
      const start = next;
      if (!folded.has(key)) for (const child of children.get(key) || []) layout(child, depth + Number(included));
      if (!included) return;
      if (next === start) next++;
      positionsNew.set(key, {x:margin + depth * column, y:margin + (start + next - 1) * row / 2});
      deepest = Math.max(deepest, depth);
    }
    for (const n of items.values()) if (!items.has(n.parent)) layout(n.key, 0);
    positions = positionsNew;
    if (!positions.has(selected)) selected = null;
    width = 2 * margin + deepest * column + nodeWidth;
    height = 2 * margin + Math.max(next - 1, 0) * row + nodeHeight;
    svg.setAttribute("viewBox", [0, 0, width, height].join(" "));
    svg.replaceChildren(definitions);
    for (const e of edges) {
      const a = positions.get(e.from), b = positions.get(e.to);
      if (!a || !b) continue;
      // Sibling task links curve outside the cards; parallel relation types use distinct ports.
      const offset = e.kind === "material" ? -9 : e.kind === "premise" ? 9 : 0;
      const forward = b.x > a.x, reverse = b.x < a.x;
      const x1 = a.x + (reverse ? 0 : nodeWidth), x2 = b.x + (forward ? 0 : nodeWidth);
      const y1 = a.y + nodeHeight / 2 + offset, y2 = b.y + nodeHeight / 2 + offset;
      const bend = forward || reverse ? (x1 + x2) / 2 : x1 + 14 + (offset + 9) / 2;
      if (!forward && !reverse) width = Math.max(width, bend + margin);
      const path = graphic("path", {d:`M${x1},${y1} C${bend},${y1} ${bend},${y2} ${x2},${y2}`,
        class:"map-edge edge-" + e.kind, "marker-end":"url(#"+markerPrefix+e.kind+")"});
      path.append(graphic("title", {}, I18n.join([relations[e.kind], e.label].filter(Boolean))));
      svg.append(path);
    }
    svg.setAttribute("viewBox", [0, 0, width, height].join(" "));
    nodeButtons.clear();
    for (const [key, {x, y}] of positions) {
      const n = items.get(key);
      const g = graphic("g", {transform:`translate(${x},${y})`, class:"map-node",
        tabindex:key === (selected || visibleOrder[0]) ? 0 : -1, role:"button", "aria-label":labels.get(key), "aria-pressed":String(key === selected), "data-key":key});
      const title = [...n.title], short = title.slice(0, 10).join("") + (title.length > 10 ? "…" : "");
      const status = states[stateOf(n)] || stateOf(n);
      g.append(graphic("title", {}, labels.get(key)), graphic("rect", {width:nodeWidth, height:nodeHeight, rx:7}),
        graphic("text", {x:12, y:25, class:"map-title"}, short),
        graphic("text", {x:12, y:46, class:"map-meta", "clip-path":"url(#"+clipId+")"}, I18n.join([types[n.type], status, folded.has(key)?t("已折叠", "Collapsed"):""].filter(Boolean))));
      g.onclick = () => select(key, true);
      g.onkeydown = ev => {
        const index = visibleOrder.indexOf(key);
        const movement = {ArrowUp:Math.max(0, index - 1), ArrowDown:Math.min(visibleOrder.length - 1, index + 1),
          Home:0, End:visibleOrder.length - 1, Enter:index, " ":index};
        if (Object.hasOwn(movement, ev.key)) {
          ev.preventDefault();
          const target = visibleOrder[movement[ev.key]];
          select(target, true);
          nodeButtons.get(target).focus({preventScroll:true});
        }
      };
      svg.append(g);
      nodeButtons.set(key, g);
    }
    updateChoices();
    zoom(scale);
    showDetails();
  }
  filter.onchange = () => {folded.clear(); draw();};
  search.oninput = updateChoices;
  search.onkeydown = ev => {
    if (ev.key === "Enter" && !ev.isComposing) {
      ev.preventDefault();
      chooser.focus();
      if (chooser.options.length === 2) { chooser.selectedIndex = 1; chooser.onchange(); }
    }
  };
  chooser.onchange = () => {
    const key = chooser.value;
    if (key && !positions.has(key)) {
      for (let n = items.get(key); items.has(n.parent); n = items.get(n.parent)) folded.delete(n.parent);
      draw();
    }
    select(key, true);
  };
  let drag = null;
  viewport.onpointerdown = ev => {
    if (!ev.isPrimary || ev.button !== 0 || ev.target.closest(".map-node")) return;
    drag = {x:ev.clientX, y:ev.clientY, left:viewport.scrollLeft, top:viewport.scrollTop};
    viewport.setPointerCapture(ev.pointerId);
  };
  viewport.onpointermove = ev => {
    if (!drag) return;
    viewport.scrollLeft = drag.left + drag.x - ev.clientX;
    viewport.scrollTop = drag.top + drag.y - ev.clientY;
  };
  viewport.onlostpointercapture = () => {drag = null;};
  draw();
  return wrap;
}
