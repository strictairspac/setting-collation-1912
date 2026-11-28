import { api } from "../api/workbench.js";
import { errorText, field } from "../components/common/fields.js";
import { empty, pageHeading, section } from "../components/common/panel.js";
import { resultTable, table } from "../components/common/table.js";
import { submit } from "../hooks/submit.js";
import { el } from "../utils/dom.js";
import { cell, download, time } from "../utils/format.js";

function receiveKey() {
  return crypto.randomUUID();
}

function reviewForm(id, saved) {
  const form = el("form", {id: "review-form"},
    field("复核意见", el("textarea", {name: "note", required: true, minlength: 3, maxlength: 500, rows: 3})),
    errorText(), el("button", {type: "submit"}, "签署复核"));
  submit(form, async values => saved(await api.submitReview(id, {note: values.get("note")})));
  return form;
}

function signature(review) {
  return el("div", {"data-testid": "reviewed", class: "signature"},
    el("strong", {}, `已签署 · ${review.actor}`), el("p", {}, review.note), el("time", {}, time(review.created_at)));
}

function sheetTable(sheet) {
  return table(
    ["工票 ID", "原签署工作间", "原票号", "目标票号", "现属工作间", "现票号", "调拨次数"],
    sheet.tickets.map(ticket => [
      ticket.ticket_id,
      ticket.source_workshop,
      ticket.source_code,
      ticket.signed_code,
      ticket.workshop,
      ticket.code,
      ticket.transfer_count,
    ]),
    "签署单票面");
}

function moveForm(sheet, onAccepted) {
  const tickets = sheet.tickets;
  const workshops = [...new Set(tickets.map(ticket => ticket.workshop))].sort();
  let key = receiveKey();
  const keyText = el("code", {"data-testid": "receipt-key"}, key);
  const picker = el("select", {name: "ticket_id", required: true, "aria-label": "选择工票"},
    tickets.map(ticket => el("option", {value: ticket.ticket_id},
      `${ticket.ticket_id} · ${ticket.workshop} · ${ticket.code}`)));
  const destination = el("input", {
    name: "to_workshop", required: true, maxlength: 32, list: "workshop-options", placeholder: "如 南间",
  });
  const options = el("datalist", {id: "workshop-options"}, workshops.map(name => el("option", {value: name})));
  const issue = errorText();
  const form = el("form", {id: "move-form"},
    field("选择工票", picker, "只能调拨本签署单里的票；新号随票移走。"),
    field("调至工作间", destination, "可输入新工作间；列表中是本单现有工作间。"),
    options,
    el("p", {class: "hint"}, "回执键 ", keyText, " 记下它，回执丢失时可按此键找回。"),
    issue, el("button", {type: "submit"}, "确认调拨"));
  submit(form, async values => {
    const ticketId = values.get("ticket_id");
    const current = tickets.find(ticket => ticket.ticket_id === ticketId);
    const body = {
      receipt_key: key,
      moves: [{ticket_id: ticketId, expected_workshop: current.workshop, to_workshop: values.get("to_workshop").trim()}],
    };
    const receipt = await api.transfer(sheet.run_id, body);
    // Keep the same key until success so a lost response can be retried safely.
    key = receiveKey();
    keyText.textContent = key;
    issue.textContent = receipt.replayed
      ? "该回执此前已入账，未再次挪票。"
      : `已调拨 ${receipt.moves.length} 张，回执 #${receipt.id}。`;
    onAccepted(receipt);
  });
  return form;
}

function receiptLookup(sheet, onFound) {
  const keyInput = el("input", {name: "key", required: true, maxlength: 128, placeholder: "回执键", "aria-label": "回执键"});
  const issue = errorText();
  const form = el("form", {id: "receipt-form"},
    field("按回执键找回", keyInput, "即使票据已再次调走，也返回最初那份回执。"),
    issue, el("button", {type: "submit"}, "找回回执"));
  submit(form, async values => {
    try {
      onFound(await api.receipt(sheet.run_id, values.get("key").trim()));
    } catch (error) {
      issue.textContent = error.message;
    }
  });
  return form;
}

function receiptCard(receipt) {
  return el("div", {class: "signature", "data-testid": "receipt"},
    el("strong", {}, `回执 #${receipt.id} · ${receipt.actor}`),
    el("time", {}, time(receipt.created_at)),
    receipt.replayed ? el("span", {class: "status"}, "补发回执") : null,
    table(["工票 ID", "调出", "现属", "票号"], receipt.moves.map(move =>
      [move.ticket_id, move.from_workshop, move.to_workshop, move.to_code]), "回执明细"));
}

function lookup(config) {
  const results = el("div", {});
  const input = el("input", {name: "query", maxlength: 60, placeholder: "工票 ID、票号或工作间", "aria-label": "查票"});
  const form = el("form", {class: "queue-form"},
    field("查票", input), el("button", {type: "submit"}, "查询"));
  form.addEventListener("submit", async event => {
    event.preventDefault();
    results.replaceChildren(el("p", {class: "empty"}, "查询中…"));
    try {
      const hits = await api.handoverLookup(input.value.trim());
      results.replaceChildren(hits.length ? table(
        ["工票 ID", "现属工作间", "现票号", "原签署工作间", "原票号", "签署单", "调拨次数"],
        hits.map(hit => [
          hit.ticket_id, hit.workshop, hit.code, hit.source_workshop, hit.source_code,
          el("a", {href: `#handover/${hit.run_id}`}, `#${hit.run_id} ${hit.case_title}`),
          hit.transfer_count,
        ]), "查票结果") : empty("没有匹配的工票。"));
    } catch (error) {
      results.replaceChildren(el("p", {role: "alert"}, error.message));
    }
  });
  return el("div", {}, form, results);
}

export async function handoverPage(config, user, route) {
  const runs = (await api.runs()).filter(item => item.status === "done");
  const run = route.id ? await api.run(route.id) : runs[0];
  if (!run?.result) return el("div", {class: "page"},
    pageHeading(config.modules[3], null), empty("成功执行一个批次后可以查看、签核和下载证据。"),
    el("a", {href: "#runs"}, config.modules[2]));

  const [review, sheet, receipts] = await Promise.all([
    api.review(run.id), api.handover(run.id), api.receipts(run.id),
  ]);
  const issue = errorText();
  const button = el("button", {type: "button", onclick: async () => {
    button.disabled = true;
    issue.textContent = "";
    try {
      await download(await api.export(run.id), `evidence-${run.id}.json`);
    } catch (error) {
      issue.textContent = error.message;
    } finally {
      button.disabled = false;
    }
  }}, "导出证据");
  const signing = el("div", {});
  signing.append(review ? signature(review) : user.role === "reviewer" ?
    reviewForm(run.id, data => signing.replaceChildren(signature(data))) : empty("待复核员签署。"));
  const options = el("select", {"aria-label": "选择已完成的批次", onchange: event => {
    location.hash = `handover/${event.target.value}`;
  }}, runs.map(item => el("option", {value: item.id, selected: item.id === run.id}, `#${item.id} ${item.case_title}`)));

  const board = el("div", {class: "stack"});
  const transferBox = el("div", {});
  const receiptBox = el("div", {});
  const movable = user.role === "operator" && sheet.eligible;
  const renderMovable = current => {
    transferBox.replaceChildren(current.eligible ? moveForm(current, accepted) :
      empty(current.reason || "当前批次不能调拨。"));
  };
  const accepted = async receipt => {
    receiptBox.replaceChildren(receiptCard(receipt));
    const next = await api.handover(run.id);
    board.replaceChildren(sheetTable(next));
    // Rebuild the picker so it offers the workshops as they now stand.
    renderMovable(next);
  };
  board.replaceChildren(sheetTable(sheet));
  if (movable) renderMovable(sheet);

  return el("div", {class: "page evidence"},
    pageHeading(config.modules[3], run.case_title, button),
    issue, options,
    el("section", {class: "feature evidence-summary"}, el("div", {}, el("h2", {}, "批次判定"), el("p", {}, run.result.summary)),
      el("details", {}, el("summary", {}, "证据摘要"), el("code", {}, run.digest))),
    el("dl", {class: "metrics"}, Object.entries(run.result.metrics).map(([label, value]) =>
      el("div", {}, el("dt", {}, label), el("dd", {}, cell(value))))),
    section("业务结果明细", run.result.rows.length ? resultTable(run.result.rows) : empty("此批次无明细。")),
    section("签署单票面", board),
    section("工票调拨", movable ? transferBox :
      empty(sheet.reason || "当前账号可查看调拨结果，调拨由资料操作员执行。")),
    section("回执", receiptLookup(sheet, receipt => receiptBox.replaceChildren(receiptCard(receipt))),
      receiptBox,
      receipts.length ? table(["回执", "操作员", "时间", "明细"], receipts.map(receipt =>
        [receipt.id, receipt.actor, time(receipt.created_at), receipt.moves.map(move => `${move.ticket_id}→${move.to_workshop}`).join("、")]),
        "已有回执") : empty("还没有调拨回执。")),
    section("查票", lookup(config)),
    section("复核签署", signing));
}
