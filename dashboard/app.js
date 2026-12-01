(() => {
  "use strict";

  const state = {
    data: null,
    selectedRunId: null,
    selectedProvider: null,
    selectedCase: "01",
    selectedAttempt: 1,
    activeView: "overview",
  };

  function esc(val) {
    if (val === null || val === undefined) return "";
    return String(val)
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;");
  }

  function fmtNum(val, digits = 3) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    return Number(val).toFixed(digits);
  }

  function fmtPct(val) {
    if (val === null || val === undefined || Number.isNaN(val)) return "—";
    return `${(Number(val) * 100).toFixed(1)}%`;
  }

  function statusTag(status) {
    if (status === "COMPLETED") return `<span class="tag tag-solid">[COMPLETED]</span>`;
    if (status === "QUOTA_STOP") return `<span class="tag tag-striped">[QUOTA_STOP]</span>`;
    if (status === "UNATTEMPTED") return `<span class="tag tag-muted">[UNATTEMPTED]</span>`;
    return `<span class="tag">[${esc(status)}]</span>`;
  }

  function verdictTag(verdict) {
    if (verdict === "CAUGHT" || verdict === "QUIET_TN") {
      return `<span class="tag tag-solid">[${esc(verdict)}]</span>`;
    }
    if (verdict === "DISPUTED") {
      return `<span class="tag tag-striped">[DISPUTED]</span>`;
    }
    if (verdict === "UNATTEMPTED") {
      return `<span class="tag tag-muted">[UNATTEMPTED]</span>`;
    }
    return `<span class="tag">[${esc(verdict)}]</span>`;
  }

  function noteStorageKey(runId, provider, caseId, attempt) {
    return `arb_audit_note::${runId || "static"}::${provider}::${caseId}::${attempt}`;
  }

  function verdictStorageKey(runId, provider, caseId, attempt) {
    return `arb_audit_verdict::${runId || "static"}::${provider}::${caseId}::${attempt}`;
  }

  function currentRun() {
    const runs = state.data?.runs || [];
    if (!runs.length) return null;
    return runs.find((r) => r.run_id === state.selectedRunId) || runs[0];
  }

  async function loadData() {
    // Live server serves fresh /api/data.json; static export provides window.__BENCHMARK_DATA__ via data.js
    if (window.location.protocol !== "file:") {
      try {
        const res = await fetch("/api/data.json", { cache: "no-store" });
        if (res.ok) {
          state.data = await res.json();
          return;
        }
      } catch (_) {
        // Fall through to window.__BENCHMARK_DATA__
      }
    }
    if (window.__BENCHMARK_DATA__) {
      state.data = window.__BENCHMARK_DATA__;
      return;
    }
    throw new Error("No benchmark data source found (neither /api/data.json nor data.js).");
  }

  function syncSelectors() {
    const runSelect = document.getElementById("run-select");
    const runs = state.data.runs || [];
    if (!runs.length) {
      runSelect.innerHTML = `<option value="">NO RUNS IN runs/</option>`;
      state.selectedRunId = null;
    } else {
      if (!state.selectedRunId || !runs.some((r) => r.run_id === state.selectedRunId)) {
        state.selectedRunId = runs[0].run_id;
      }
      runSelect.innerHTML = runs
        .map(
          (r) =>
            `<option value="${esc(r.run_id)}" ${r.run_id === state.selectedRunId ? "selected" : ""}>${esc(r.run_id)} (${esc(r.context)})</option>`
        )
        .join("");
    }

    const run = currentRun();
    const lockHash = run ? run.config_hash : state.data.config_hashes?.config_hash;
    document.getElementById("config-hash-val").textContent = lockHash ? `${lockHash.slice(0, 16)}…` : "—";
    document.getElementById("config-hash-val").title = lockHash || "";

    const providers = run ? run.providers : [];
    if (!providers.includes(state.selectedProvider)) {
      state.selectedProvider = providers[0] || "";
    }
    const inspProv = document.getElementById("insp-provider");
    inspProv.innerHTML = providers.length
      ? providers.map((p) => `<option value="${esc(p)}" ${p === state.selectedProvider ? "selected" : ""}>${esc(p)}</option>`).join("")
      : `<option value="">(no provider)</option>`;

    const caseIds = Object.keys(state.data.cases || {}).sort();
    if (!caseIds.includes(state.selectedCase)) {
      state.selectedCase = caseIds[0] || "01";
    }
    const inspCase = document.getElementById("insp-case");
    inspCase.innerHTML = caseIds
      .map((cid) => {
        const title = state.data.cases[cid]?.title || "";
        return `<option value="${esc(cid)}" ${cid === state.selectedCase ? "selected" : ""}>Case ${esc(cid)} — ${esc(title)}</option>`;
      })
      .join("");
  }

  function renderOverview() {
    const run = currentRun();
    const countersEl = document.getElementById("honesty-counters");
    const matrixEl = document.getElementById("matrix-wrap");
    const leaderboardEl = document.getElementById("leaderboard-wrap");
    const metaLine = document.getElementById("run-meta-line");
    const sharedInline = document.getElementById("shared-cases-inline");

    if (!run) {
      metaLine.textContent = "0 RUNS FOUND";
      sharedInline.textContent = "—";
      countersEl.innerHTML = `
        <div class="counter-cell"><div class="counter-label">DISTINCT PROVIDERS</div><div class="counter-value">0</div></div>
        <div class="counter-cell"><div class="counter-label">DISTINCT CASES</div><div class="counter-value">${Object.keys(state.data.cases || {}).length}</div></div>
        <div class="counter-cell"><div class="counter-label">COMPLETED PAIRS</div><div class="counter-value">0</div></div>
        <div class="counter-cell"><div class="counter-label">DETERMINISM RERUNS</div><div class="counter-value">0</div></div>
      `;
      matrixEl.innerHTML = `
        <div class="empty-state">
          <h3>No benchmark runs recorded in <code>runs/</code> yet</h3>
          <p class="subtitle">Run <code>python bench.py run --replay-dir &lt;dir&gt;</code> or <code>python bench.py run --pr-map &lt;file.json&gt;</code> to populate the Coverage-Honesty Matrix. You can still inspect all 8 cases, diffs, locked rubric rules, and AWS deployment receipts in the tabs above.</p>
        </div>
      `;
      leaderboardEl.innerHTML = `<div class="empty-state"><p class="subtitle">Leaderboard will populate once at least one run exists in <code>runs/</code>.</p></div>`;
      return;
    }

    const ch = run.coverage_honesty;
    const sc = run.status_counts || {};
    metaLine.textContent = `CONTEXT=${run.context} · UPDATED=${run.updated_at || "—"}`;
    sharedInline.textContent = ch.shared_completed_cases.length ? ch.shared_completed_cases.join(", ") : "NONE";

    countersEl.innerHTML = `
      <div class="counter-cell">
        <div class="counter-label">DISTINCT PROVIDERS</div>
        <div class="counter-value">${ch.distinct_providers_with_completed} / ${ch.distinct_providers_configured}</div>
        <div class="counter-sub">with >=1 completed case</div>
      </div>
      <div class="counter-cell">
        <div class="counter-label">DISTINCT CASES</div>
        <div class="counter-value">${ch.distinct_cases_with_completed} / ${ch.distinct_cases_configured}</div>
        <div class="counter-sub">covered by >=1 provider</div>
      </div>
      <div class="counter-cell">
        <div class="counter-label">COMPLETED PAIRS</div>
        <div class="counter-value">${ch.completed_unique_pairs} / ${ch.total_possible_pairs}</div>
        <div class="counter-sub">${fmtPct(ch.total_possible_pairs ? ch.completed_unique_pairs / ch.total_possible_pairs : 0)} matrix coverage</div>
      </div>
      <div class="counter-cell">
        <div class="counter-label">DETERMINISM RERUNS</div>
        <div class="counter-value">${ch.determinism_reruns}</div>
        <div class="counter-sub">repeat attempts (attempt &gt; 1)</div>
      </div>
      <div class="counter-cell">
        <div class="counter-label">QUOTA / ERR / TIMEOUT</div>
        <div class="counter-value">${(sc.QUOTA_STOP || 0)} / ${(sc.ERROR || 0)} / ${(sc.TIMEOUT || 0)}</div>
        <div class="counter-sub">${sc.UNATTEMPTED || 0} unattempted</div>
      </div>
    `;

    // Matrix
    const cases = run.cases || [];
    const providers = run.providers || [];
    let headHtml = `<tr><th>PROVIDER</th>`;
    for (const cid of cases) {
      const cTitle = state.data.cases[cid]?.title || "";
      headHtml += `<th class="matrix-case-head">CASE ${esc(cid)}<span class="matrix-case-title">${esc(cTitle)}</span></th>`;
    }
    headHtml += `</tr>`;

    let bodyHtml = "";
    for (const prov of providers) {
      const haltInfo = run.provider_halted?.[prov];
      const haltNote = haltInfo ? `<div class="muted mono" style="font-size:10px;margin-top:4px;">HALTED@${esc(haltInfo.case_id)}</div>` : "";
      bodyHtml += `<tr><td><strong class="mono">${esc(prov)}</strong>${haltNote}</td>`;
      for (const cid of cases) {
        const attempts = run.matrix?.[prov]?.[cid] || [];
        const latest = attempts[attempts.length - 1];
        const status = latest?.status || "UNATTEMPTED";
        const localVerdict = latest
          ? localStorage.getItem(verdictStorageKey(run.run_id, prov, cid, latest.attempt))
          : null;
        const verdict = localVerdict || latest?.verdict || status;
        const selected = state.selectedProvider === prov && state.selectedCase === cid ? "is-selected" : "";

        let metricsLine = "—";
        if (latest?.scoring_evidence) {
          const c = latest.scoring_evidence.counts;
          metricsLine = `TP:${c.true_positives} FP:${c.false_positives} FN:${c.false_negatives}`;
        } else if (latest?.error_message) {
          metricsLine = esc(latest.error_message).slice(0, 38);
        }

        const lat = latest?.duration_seconds !== null && latest?.duration_seconds !== undefined
          ? `${latest.duration_seconds}s`
          : "—";
        const pairVar = run.pair_variance?.[prov]?.[cid];
        const rerunBadge = attempts.length > 1 ? `${attempts.length}× RERUN` : `1×`;
        const varBadge = pairVar
          ? (pairVar.is_deterministic ? ` · DET` : ` · VAR SD:${fmtNum(pairVar.f1_stddev, 2)}`)
          : "";

        bodyHtml += `
          <td class="matrix-cell ${selected}" data-provider="${esc(prov)}" data-case="${esc(cid)}">
            <div class="cell-top">
              ${status === "COMPLETED" ? verdictTag(verdict) : statusTag(status)}
            </div>
            <div class="cell-metrics">${metricsLine}</div>
            <div class="cell-meta">
              <span>${rerunBadge}${varBadge}</span>
              <span>${esc(lat)}</span>
            </div>
          </td>
        `;
      }
      bodyHtml += `</tr>`;
    }

    matrixEl.innerHTML = `<table><thead>${headHtml}</thead><tbody>${bodyHtml}</tbody></table>`;

    matrixEl.querySelectorAll(".matrix-cell").forEach((cell) => {
      cell.addEventListener("click", () => {
        state.selectedProvider = cell.dataset.provider;
        state.selectedCase = cell.dataset.case;
        const attempts = run.matrix?.[state.selectedProvider]?.[state.selectedCase] || [];
        state.selectedAttempt = attempts.length ? attempts[attempts.length - 1].attempt : 1;
        syncSelectors();
        switchView("inspector");
      });
    });

    // Leaderboard
    const rows = [...(run.leaderboard || [])].sort((a, b) => {
      const f1A = a.metrics?.f1 ?? -1;
      const f1B = b.metrics?.f1 ?? -1;
      return f1B - f1A;
    });
    const lbRows = rows
      .map((row) => {
        const m = row.metrics || {};
        const d = row.denominators || {};
        const s = row.status_counts || {};
        return `
          <tr>
            <td class="mono"><strong>${esc(row.provider)}</strong></td>
            <td class="num">${s.COMPLETED || 0} / ${cases.length}</td>
            <td class="num">${fmtPct(m.precision)}</td>
            <td class="num">${fmtPct(m.recall)}</td>
            <td class="num">${fmtNum(m.f1)}</td>
            <td class="num">${fmtPct(m.false_positive_rate)} <span class="muted">(${d.false_positives ?? 0})</span></td>
            <td class="num">${fmtPct(m.severity_accuracy)}</td>
            <td class="num">${fmtPct(m.quiet_review_accuracy)}</td>
            <td class="num">${fmtPct(m.determinism_rate)}</td>
            <td class="num">${fmtNum(m.mean_f1_stddev)}</td>
            <td class="num">${m.median_latency_seconds !== null && m.median_latency_seconds !== undefined ? `${m.median_latency_seconds}s` : "—"}</td>
          </tr>
        `;
      })
      .join("");

    leaderboardEl.innerHTML = `
      <table>
        <thead>
          <tr>
            <th>PROVIDER</th>
            <th class="num">COMPLETED</th>
            <th class="num">PRECISION</th>
            <th class="num">RECALL</th>
            <th class="num">F1</th>
            <th class="num">FP RATE (RAW)</th>
            <th class="num">SEVERITY MATCH</th>
            <th class="num">QUIET ACC</th>
            <th class="num">DETERMINISM</th>
            <th class="num">F1 SD</th>
            <th class="num">MEDIAN LATENCY</th>
          </tr>
        </thead>
        <tbody>${lbRows}</tbody>
      </table>
    `;
  }

  function renderDiff(patchText) {
    if (!patchText) return `<p class="muted">No patch available.</p>`;
    const lines = patchText.split("\n");
    const html = lines
      .map((line) => {
        let cls = "diff-line";
        if (line.startsWith("@@")) cls += " diff-hunk";
        else if (line.startsWith("+") && !line.startsWith("+++")) cls += " diff-add";
        else if (line.startsWith("-") && !line.startsWith("---")) cls += " diff-del";
        return `<div class="${cls}">${esc(line) || " "}</div>`;
      })
      .join("");
    return `<div class="diff-view">${html}</div>`;
  }

  function renderInspector() {
    const run = currentRun();
    const caseId = state.selectedCase;
    const caseObj = state.data.cases?.[caseId];
    const provider = state.selectedProvider;
    const context = run ? run.context : "code-only";

    const attemptTabsEl = document.getElementById("insp-attempt-tabs");
    const bannerEl = document.getElementById("inspector-banner");
    const leftBody = document.getElementById("pane-left-body");
    const rightBody = document.getElementById("pane-right-body");
    const leftTag = document.getElementById("left-case-tag");
    const rightTag = document.getElementById("right-verdict-tag");

    const attempts = run && provider ? run.matrix?.[provider]?.[caseId] || [] : [];
    if (attempts.length && !attempts.some((a) => a.attempt === state.selectedAttempt)) {
      state.selectedAttempt = attempts[attempts.length - 1].attempt;
    }
    const rec = attempts.find((a) => a.attempt === state.selectedAttempt) || null;

    attemptTabsEl.innerHTML = attempts
      .map(
        (a) =>
          `<button class="btn ${a.attempt === state.selectedAttempt ? "is-active" : ""}" data-attempt="${a.attempt}">ATTEMPT ${a.attempt}</button>`
      )
      .join("");
    attemptTabsEl.querySelectorAll("button").forEach((btn) => {
      btn.addEventListener("click", () => {
        state.selectedAttempt = Number(btn.dataset.attempt);
        renderInspector();
      });
    });

    leftTag.textContent = `CASE ${caseId} · ${context.toUpperCase()}`;

    const localVerdict = rec
      ? localStorage.getItem(verdictStorageKey(run?.run_id, provider, caseId, rec.attempt))
      : null;
    const activeVerdict = localVerdict || rec?.verdict || "UNATTEMPTED";
    rightTag.innerHTML = verdictTag(activeVerdict);

    const pairVar = run ? run.pair_variance?.[provider]?.[caseId] : null;
    const varLine = pairVar
      ? ` · RERUN AGREEMENT: ${fmtPct(pairVar.verdict_agreement_rate)} (TP SD ${fmtNum(pairVar.tp_stddev, 2)}, FP SD ${fmtNum(pairVar.fp_stddev, 2)}, F1 SD ${fmtNum(pairVar.f1_stddev, 2)})`
      : "";

    bannerEl.innerHTML = `
      <div>
        <strong class="mono">${esc(provider || "NO PROVIDER")} · CASE ${esc(caseId)}</strong>
        <span class="muted"> — ${esc(caseObj?.title || "")}</span>
      </div>
      <div class="mono" style="font-size:12px;">
        ${rec ? `${statusTag(rec.status)} · RETRIES: ${rec.retries_used ?? 0} · LATENCY: ${rec.duration_seconds ?? "—"}s${varLine}` : statusTag("UNATTEMPTED")}
      </div>
    `;

    // Left pane: Ground truth + Diff + optional evidence.md
    if (!caseObj) {
      leftBody.innerHTML = `<p class="muted">Case not found.</p>`;
    } else {
      const expected = caseObj.contexts?.[context]?.expected_findings || [];
      const expectedHtml = expected.length
        ? expected
            .map(
              (ef) => `
              <div class="card-box">
                <div class="mono" style="font-size:12px;margin-bottom:4px;">
                  <strong>${esc(ef.id)}</strong> · <span class="tag">${esc(ef.severity.toUpperCase())}</span>
                  · <code>${esc(ef.file)}</code>${ef.symbol ? ` · <code>${esc(ef.symbol)}</code>` : ""}
                </div>
                <div>${esc(ef.summary)}</div>
              </div>
            `
            )
            .join("")
        : `<div class="card-box"><span class="tag tag-solid">[BENIGN CHANGE]</span> Zero defects expected; quiet review is optimal.</div>`;

      const evidenceHtml = caseObj.evidence
        ? `
          <div class="block">
            <h3>Deployment Evidence Snapshot (${context === "with-evidence" ? "INCLUDED IN CONTEXT" : "EXCLUDED IN CODE-ONLY"})</h3>
            <pre class="json-box">${esc(caseObj.evidence)}</pre>
          </div>
        `
        : "";

      leftBody.innerHTML = `
        <div class="block">
          <h3>PR Description</h3>
          <div class="card-box">
            <div><strong>${esc(caseObj.title)}</strong></div>
            <p style="margin:6px 0 0 0;">${esc(caseObj.body)}</p>
          </div>
        </div>
        <div class="block">
          <h3>Pre-Registered Ground Truth (${esc(context)})</h3>
          ${expectedHtml}
        </div>
        <div class="block">
          <h3>Case Patch (change.patch)</h3>
          ${renderDiff(caseObj.patch)}
        </div>
        ${evidenceHtml}
      `;
    }

    // Right pane: Reviewer comments, PR URL, scoring evidence, raw JSON, dispute notes
    if (!rec) {
      rightBody.innerHTML = `<div class="empty-state"><p class="subtitle">No attempt data recorded for this (provider, case) pair yet.</p></div>`;
      return;
    }

    const prLink = rec.pr_url
      ? `<a href="${esc(rec.pr_url)}" target="_blank" rel="noopener noreferrer">${esc(rec.pr_url)}</a>`
      : `<span class="muted">None (local/replay capture)</span>`;

    const parsed = rec.parsed_findings;
    const decisions = rec.scoring_evidence?.finding_decisions || [];
    const decisionByFinding = Object.fromEntries(decisions.map((d) => [d.finding_id, d]));

    let findingsHtml = "";
    if (rec.terminal_error) {
      findingsHtml = `
        <div class="card-box">
          <div class="mono"><strong>${esc(rec.terminal_error.error_type || rec.status)}</strong></div>
          <p style="margin:6px 0 0 0;">${esc(rec.terminal_error.message || rec.error_message || "")}</p>
        </div>
      `;
    } else if (parsed?.findings?.length) {
      findingsHtml = parsed.findings
        .map((f) => {
          const dec = decisionByFinding[f.finding_id];
          const cUrl = f.comment_url
            ? `<a href="${esc(f.comment_url)}" target="_blank" rel="noopener noreferrer">comment link</a>`
            : "no URL";
          return `
            <div class="card-box">
              <div style="display:flex;justify-content:space-between;gap:8px;flex-wrap:wrap;margin-bottom:6px;">
                <span class="mono"><strong>${esc(f.finding_id)}</strong> · [${esc((f.severity || "medium").toUpperCase())}] · <code>${esc(f.file || "general")}${f.line ? `:${f.line}` : ""}</code></span>
                <span>${dec ? `<span class="tag">${esc(dec.outcome)}</span>` : ""}</span>
              </div>
              <div style="font-weight:600;margin-bottom:4px;">${esc(f.title)}</div>
              <div style="white-space:pre-wrap;">${esc(f.body)}</div>
              <div class="mono muted" style="font-size:11px;margin-top:6px;">${cUrl}${dec?.expected_finding_id ? ` · matched: ${esc(dec.expected_finding_id)}` : ""}</div>
            </div>
          `;
        })
        .join("");
    } else {
      findingsHtml = `<div class="card-box"><span class="tag">[QUIET REVIEW]</span> Zero defect findings reported by reviewer.</div>`;
    }

    const noteKey = noteStorageKey(run?.run_id, provider, caseId, rec.attempt);
    const vKey = verdictStorageKey(run?.run_id, provider, caseId, rec.attempt);
    const savedNote = localStorage.getItem(noteKey) || "";
    const overrideExample = parsed?.findings?.length
      ? JSON.stringify(
          {
            [parsed.findings[0].finding_id]: {
              outcome: "TRUE_POSITIVE",
              expected_finding_id: (caseObj?.contexts?.[context]?.expected_findings?.[0]?.id) || null,
              reason: savedNote || "Auditor verification note",
            },
          },
          null,
          2
        )
      : "{}";

    rightBody.innerHTML = `
      <div class="block">
        <h3>Traceability Links</h3>
        <div class="card-box mono" style="font-size:12px;">
          <div>PR URL: ${prLink}</div>
          <div>Artifact Dir: <code>${esc(rec.artifact_dir || "—")}</code></div>
          <div>Commits: <code>${esc((rec.base_commit || "—").slice(0, 10))}..${esc((rec.head_commit || "—").slice(0, 10))}</code></div>
        </div>
      </div>

      <div class="block">
        <h3>Parsed Reviewer Findings &amp; Rubric Decisions</h3>
        ${findingsHtml}
      </div>

      <div class="block">
        <h3>Verification Verdict &amp; Reviewer Notes</h3>
        <div class="card-box">
          <div style="display:flex;gap:6px;flex-wrap:wrap;margin-bottom:10px;" id="verdict-buttons">
            ${["CAUGHT", "MISSED", "FALSE_POSITIVE", "DISPUTED"]
              .map(
                (v) =>
                  `<button class="btn ${activeVerdict === v ? "is-active" : ""}" data-verdict="${v}">${v}</button>`
              )
              .join("")}
          </div>
          <textarea id="auditor-note-input" class="notes-textarea" placeholder="Record verification or dispute rationale here (persisted locally in browser + exportable as judge_overrides.json)...">${esc(savedNote)}</textarea>
          <div class="muted mono" style="font-size:11px;margin-top:8px;">
            To lock an override into re-scoring, save <code>judge_overrides.json</code> in <code>${esc(rec.artifact_dir || "")}</code> and run <code>python bench.py score --run-id ${esc(run?.run_id || "")}</code>.
          </div>
          <pre class="json-box" style="margin-top:8px;" id="override-preview">${esc(overrideExample)}</pre>
        </div>
      </div>

      <div class="block">
        <h3>Raw Payload &amp; Scoring Evidence JSON</h3>
        <div style="display:flex;gap:6px;margin-bottom:8px;">
          <button class="btn is-active" id="tab-raw-json">raw_payload.json</button>
          <button class="btn" id="tab-score-json">scoring_evidence.json</button>
        </div>
        <pre class="json-box" id="json-inspector-pre">${esc(JSON.stringify(rec.raw_payload || rec.terminal_error || {}, null, 2))}</pre>
      </div>
    `;

    rightBody.querySelectorAll("#verdict-buttons button").forEach((btn) => {
      btn.addEventListener("click", () => {
        localStorage.setItem(vKey, btn.dataset.verdict);
        renderOverview();
        renderInspector();
      });
    });

    const noteInput = document.getElementById("auditor-note-input");
    noteInput.addEventListener("input", () => {
      localStorage.setItem(noteKey, noteInput.value);
    });

    const jsonPre = document.getElementById("json-inspector-pre");
    const btnRaw = document.getElementById("tab-raw-json");
    const btnScore = document.getElementById("tab-score-json");
    btnRaw.addEventListener("click", () => {
      btnRaw.classList.add("is-active");
      btnScore.classList.remove("is-active");
      jsonPre.textContent = JSON.stringify(rec.raw_payload || rec.terminal_error || {}, null, 2);
    });
    btnScore.addEventListener("click", () => {
      btnScore.classList.add("is-active");
      btnRaw.classList.remove("is-active");
      jsonPre.textContent = JSON.stringify(rec.scoring_evidence || {}, null, 2);
    });
  }

  function renderAudit() {
    const receiptsWrap = document.getElementById("aws-receipts-wrap");
    const exposureWrap = document.getElementById("exposure-wrap");
    const isoWrap = document.getElementById("isolation-log-wrap");

    const receipts = state.data.aws_receipts || [];
    if (!receipts.length) {
      receiptsWrap.innerHTML = `
        <div class="empty-state">
          <h3>No AWS verification receipts detected</h3>
          <p class="subtitle">Run <code>scripts/verify-aws.sh --region "$AWS_REGION" --out receipts/aws-verify.json</code> after deploying via GitHub Actions to display the live CI → AWS Lambda commit trace here.</p>
        </div>
      `;
    } else {
      receiptsWrap.innerHTML = receipts
        .map((r) => {
          const gh = r.github_actions || {};
          const aws = r.aws || {};
          const lResp = aws.lambda_response || r.lambda_response || {};
          const ghLink = gh.url
            ? `<a href="${esc(gh.url)}" target="_blank" rel="noopener noreferrer">${esc(gh.url)}</a>`
            : "—";
          return `
            <div class="receipt-card">
              <div style="display:flex;justify-content:space-between;gap:12px;flex-wrap:wrap;">
                <span class="mono"><strong>${esc(r.source_file)}</strong> · VERIFIED ${esc(r.verified_at_utc || "—")}</span>
                <span class="tag tag-solid">[AWS VERIFIED]</span>
              </div>
              <div class="kv-grid">
                <div class="kv-item"><div class="kv-label">COMMIT SHA</div><div class="kv-val">${esc(r.commit_sha || lResp.commit || "—")}</div></div>
                <div class="kv-item"><div class="kv-label">GITHUB ACTIONS RUN</div><div class="kv-val">${ghLink} (${esc(gh.conclusion || gh.status || "—")})</div></div>
                <div class="kv-item"><div class="kv-label">AWS FUNCTION / STACK</div><div class="kv-val">${esc(aws.stack_name || "ai-review-bench")} (${esc(aws.region || "—")})</div></div>
                <div class="kv-item"><div class="kv-label">LAMBDA REQUEST ID</div><div class="kv-val">${esc(lResp.request_id || "—")}</div></div>
                <div class="kv-item"><div class="kv-label">DELIVERED / RECEIPT AT</div><div class="kv-val">delivered=${esc(lResp.delivered_this_run ?? "—")} · receipt_at=${esc(lResp.receipt_at ?? "—")}</div></div>
                <div class="kv-item"><div class="kv-label">SUMMARY</div><div class="kv-val">${esc(JSON.stringify(lResp.summary || {}))}</div></div>
              </div>
            </div>
          `;
        })
        .join("");
    }

    const run = currentRun();
    if (!run) {
      exposureWrap.innerHTML = `<div class="empty-state"><p class="subtitle">No active run selected.</p></div>`;
      isoWrap.innerHTML = `<div class="empty-state"><p class="subtitle">No active run selected.</p></div>`;
      return;
    }

    const exposures = run.unavoidable_metadata_exposure || [];
    exposureWrap.innerHTML = exposures.length
      ? `
        <table>
          <thead><tr><th>SURFACE</th><th>EXPOSURE DETAIL</th><th>MITIGATION</th></tr></thead>
          <tbody>
            ${exposures
              .map(
                (e) =>
                  `<tr><td class="mono">${esc(e.surface)}</td><td>${esc(e.detail)}</td><td>${esc(e.mitigation)}</td></tr>`
              )
              .join("")}
          </tbody>
        </table>
      `
      : `<div class="empty-state"><p class="subtitle">No exposure records in manifest.</p></div>`;

    const audits = Object.entries(run.isolation_audits || {});
    isoWrap.innerHTML = audits.length
      ? `
        <table>
          <thead><tr><th>ATTEMPT KEY</th><th>STATUS</th><th>PATCHED FILES</th><th>EVIDENCE</th><th>EXCLUDED PROVIDERS</th></tr></thead>
          <tbody>
            ${audits
              .map(
                ([key, a]) => `
                <tr>
                  <td class="mono">${esc(key)}</td>
                  <td>${a.passed ? `<span class="tag tag-solid">[PASS]</span>` : `<span class="tag">[FAIL]</span>`}</td>
                  <td class="mono">${esc((a.patched_files || []).join(", "))}</td>
                  <td class="mono">${a.evidence_included ? "INCLUDED" : "EXCLUDED"}</td>
                  <td class="mono">${esc((a.other_providers_excluded || []).join(", "))}</td>
                </tr>
              `
              )
              .join("")}
          </tbody>
        </table>
      `
      : `<div class="empty-state"><p class="subtitle">No per-attempt isolation audits logged yet.</p></div>`;
  }

  function renderRubric() {
    const el = document.getElementById("rubric-spec-wrap");
    const r = state.data.rubric;
    const hashes = state.data.config_hashes || {};
    const outcomes = Object.entries(r.classification_outcomes || {})
      .map(([k, v]) => `<tr><td class="mono"><strong>${esc(k)}</strong></td><td>${esc(v)}</td></tr>`)
      .join("");

    el.innerHTML = `
      <div class="receipt-card">
        <h3>Configuration Lock</h3>
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">RUBRIC ID</div><div class="kv-val">${esc(r.rubric_id)} (v${esc(r.schema_version)})</div></div>
          <div class="kv-item"><div class="kv-label">RUBRIC SHA-256</div><div class="kv-val">${esc(hashes.rubric_hash)}</div></div>
          <div class="kv-item"><div class="kv-label">GROUND TRUTH SHA-256</div><div class="kv-val">${esc(hashes.ground_truth_hash)}</div></div>
          <div class="kv-item"><div class="kv-label">COMBINED LOCK HASH</div><div class="kv-val">${esc(hashes.config_hash)}</div></div>
        </div>
      </div>

      <div class="table-wrap spaced">
        <table>
          <thead><tr><th>OUTCOME CLASS</th><th>DEFINITION</th></tr></thead>
          <tbody>${outcomes}</tbody>
        </table>
      </div>

      <div class="spaced">
        <h3>Scoring Rules JSON</h3>
        <pre class="json-box">${esc(JSON.stringify(r.scoring_rules, null, 2))}</pre>
      </div>
    `;
  }

  function switchView(viewName) {
    state.activeView = viewName;
    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.classList.toggle("is-active", btn.dataset.view === viewName);
    });
    document.querySelectorAll(".view").forEach((sec) => {
      sec.classList.toggle("is-active", sec.id === `view-${viewName}`);
    });
    if (viewName === "overview") renderOverview();
    if (viewName === "inspector") renderInspector();
    if (viewName === "audit") renderAudit();
    if (viewName === "rubric") renderRubric();
  }

  async function init() {
    await loadData();
    syncSelectors();

    document.querySelectorAll(".nav-tab").forEach((btn) => {
      btn.addEventListener("click", () => switchView(btn.dataset.view));
    });

    document.getElementById("run-select").addEventListener("change", (e) => {
      state.selectedRunId = e.target.value;
      syncSelectors();
      switchView(state.activeView);
    });

    document.getElementById("insp-provider").addEventListener("change", (e) => {
      state.selectedProvider = e.target.value;
      renderInspector();
    });

    document.getElementById("insp-case").addEventListener("change", (e) => {
      state.selectedCase = e.target.value;
      renderInspector();
    });

    renderOverview();
    renderInspector();
    renderAudit();
    renderRubric();
  }

  init().catch((err) => {
    document.body.innerHTML = `<main class="container"><div class="empty-state"><h2>Dashboard Load Error</h2><pre class="json-box">${esc(err.stack || err.message)}</pre></div></main>`;
  });
})();
