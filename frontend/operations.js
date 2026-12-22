function ageLabel(seconds) {
  if (seconds == null) return "None";
  if (seconds < 60) return "Less than a minute";
  if (seconds < 3600) return Math.floor(seconds / 60) + " min";
  if (seconds < 86400) return Math.floor(seconds / 3600) + " hr";
  return Math.floor(seconds / 86400) + " days";
}

function operationsPanel(operations) {
  const panel = section("Operations");
  const refresh = node("button", "Refresh operations", { type: "button" });
  refresh.addEventListener("click", render);
  panel.append(node("p", operations.dispatch_paused ? "Outbound email paused across all openings" :
    "Outbound email dispatch enabled", { class: "badge" }), refresh);
  panel.append(node("p", "Resumes processed in the last hour · " + operations.resumes_processed_last_hour));
  const queue = operations.oldest_eligible_queue_age_seconds;
  panel.append(node("p", "Oldest eligible queued task · " + ageLabel(queue), { class: "muted" }));
  const grid = node("div", null, { class: "grid operations-grid" });
  const groups = [["job_criteria", "Job criteria"], ["screening", "Screening decisions"], ["email", "Email draft versions"]];
  grid.append(section("Pending approvals", list(groups.map(([key, label]) => {
    const pending = operations.pending_approvals[key];
    const row = node("div");
    row.append(node("strong", label + " · " + pending.count),
      node("p", "Oldest pending · " + ageLabel(pending.oldest_age_seconds), { class: "muted" }));
    return row;
  }), "")));
  grid.append(section("Task status", list(operations.tasks.map(task =>
    node("span", pretty(task.kind) + " · " + pretty(task.status) + " · " + task.count)), "No task activity.")));
  const deliveries = Object.entries(operations.email_delivery);
  grid.append(section("Email delivery", list(deliveries.map(([state, count]) =>
    node("span", pretty(state) + " · " + count)), "No approved email sends."),
    node("p", "Unmatched replies · " + operations.unmatched_replies)));
  grid.append(section("Model calls", list(operations.model_calls.map(model => {
    const row = node("div");
    row.append(node("strong", pretty(model.stage) + " · " + model.model_id),
      node("p", model.calls + " calls · " + model.failures + " failed · mean " + model.average_latency_ms + " ms"));
    if (model.input_tokens != null && model.output_tokens != null) {
      row.append(node("p", model.input_tokens + " input tokens · " + model.output_tokens + " output tokens", { class: "muted" }));
    }
    row.append(node("p", model.priced_calls ?
      "Estimated cost $" + model.estimated_usd.toFixed(6) + " (" + model.priced_calls + " priced calls)" :
      "Cost unavailable · no configured rates or usage", { class: "muted" }));
    return row;
  }), "No model provider calls recorded.")));
  if (operations.agent_work.length) {
    grid.append(section("What the agents prepared", list(operations.agent_work.map(agent => {
      const row = node("div");
      const counts = [["approved as prepared", agent.unchanged], ["completed by a person", agent.filled_in], ["approved with changes", agent.edited], ["written to read", agent.for_reading], ["discarded", agent.discarded], ["done by hand instead", agent.done_by_hand],
        ["out of date", agent.out_of_date], ["not applied", agent.not_applied], ["waiting", agent.waiting], ["prepared in shadow", agent.shadow]].filter(([, count]) => count);
      row.append(node("strong", pretty(agent.agent)), node("p", counts.map(([label, count]) => count + " " + label).join(" · ") || "Nothing prepared yet"));
      if (agent.calls) row.append(node("p", agent.calls + " model calls · " + agent.seconds + " s · $" + agent.usd.toFixed(4) +
        (agent.unpriced_calls ? " (" + agent.unpriced_calls + " calls without a price)" : ""), { class: "muted" }));
      return row;
    }), "")));
  }
  const shadow = operations.agent_shadow;
  if (shadow) {
    const percent = value => value == null ? "not enough data" : Math.round(value * 100) + "%";
    const rows = shadow.per_criterion.map(item =>
      node("span", item.criterion + " · " + percent(item.agreement) + " agree (" + item.agree + "/" + item.total + ")"));
    grid.append(section("Screening agent · " + pretty(shadow.mode), list(rows, "No compared runs yet."),
      node("p", shadow.compared + " compared of " + shadow.runs + " runs · " + shadow.halted + " sent to review · " +
        shadow.failed + " failed"),
      node("p", "Recommendation agreement · " + percent(shadow.recommendation_agreement)),
      node("p", "Per run · " + shadow.seconds_per_run + " s · $" + shadow.usd_per_run.toFixed(4) +
        (shadow.usd_unknown_runs ? " (some runs unpriced)" : ""), { class: "muted" }),
      node("p", shadow.mode === "shadow" ? "Shadow results are not shown to recruiters and do not change decisions." :
        "The agent's findings are binding.", { class: "muted" })));
  }
  panel.append(grid);
  return panel;
}
