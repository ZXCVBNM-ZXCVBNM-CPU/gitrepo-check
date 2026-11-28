const $ = (id) => document.getElementById(id);
function item(container, label, detail, className = "") {
  const li = document.createElement("li");
  const span = document.createElement("span");
  span.className = className;
  span.textContent = label;
  li.append(span);
  if (detail) {
    const extra = document.createElement("span");
    extra.className = "pill";
    extra.textContent = detail;
    li.append(extra);
  }
  container.append(li);
  return li;
}
function show(report) {
  $("report").hidden = false;
  $("score").textContent = report.score;
  $("grade").textContent = report.grade;
  $("repository").href = report.repository;
  $("repository").textContent = report.repository;
  $("commit").textContent = report.commit;
  const stats = report.stats;
  $("scope").textContent = `已扫描 ${stats.scanned_files} 个文件，跳过 ${stats.skipped_files} 个${stats.partial ? "；扫描不完整，分数可能偏高" : ""}`;
  const checks = $("checks");
  checks.replaceChildren();
  for (const [key, label] of [["readme", "根目录 README"], ["dependencies", "根目录依赖清单"], ["startup", "常见启动入口"]]) {
    item(checks, label, report.checks[key] ? "已发现" : "未发现", report.checks[key] ? "pass" : "fail");
  }
  const deductions = $("deductions");
  deductions.replaceChildren();
  if (!report.deductions.length) item(deductions, "无扣分项", "✓", "pass");
  report.deductions.forEach((d) => item(deductions, d.reason, `−${d.points} 分`));
  const counts = report.finding_counts;
  $("counts").textContent = `敏感 ${counts.secret} · .env ${counts.env} · 路径 ${counts.path} · Windows ${counts.windows}`;
  const findings = $("findings");
  findings.replaceChildren();
  if (!report.findings.length) item(findings, "未发现规则匹配的风险", "✓", "pass");
  const priority = {"高": 0, "中": 1, "低": 2};
  for (const f of [...report.findings].sort((a, b) => priority[a.severity] - priority[b.severity])) {
    const li = item(findings, f.severity, "", f.severity === "高" ? "high" : "medium");
    const content = document.createElement("div");
    content.className = "risk-content";
    const title = document.createElement("div");
    title.textContent = f.title;
    const location = document.createElement("small");
    location.textContent = `${f.file}${f.line ? `:${f.line}` : ""}`;
    content.append(title, location);
    li.append(content);
  }
  if (stats.partial) $("message").textContent = "注意：扫描不完整，请谨慎解读未发现的项目和评分。";
}
$("form").addEventListener("submit", async (event) => {
  event.preventDefault();
  $("report").hidden = true;
  $("message").textContent = "正在获取仓库并分析，请稍候…";
  $("submit").disabled = true;
  try {
    const response = await fetch("/api/analyze", {
      method: "POST", headers: {"Content-Type": "application/json"},
      body: JSON.stringify({url: $("url").value.trim()})
    });
    const data = await response.json();
    if (!response.ok) throw new Error(data.error || "请求失败");
    $("message").textContent = "";
    show(data);
  } catch (error) {
    $("message").textContent = error.message || "网络错误，请稍后重试";
  } finally {
    $("submit").disabled = false;
  }
});
