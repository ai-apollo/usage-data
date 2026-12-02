// AIレート制限・使用量 ウィジェット（Scriptable用）
// 作成: モカ 2026-11-29
// 原型: tetumemoさんの投稿（Museに各AIのレート制限がわかるウィジェットを作ってもらった）
//
// 仕組み:
// - モカ（VM側）が定期的に作る usage-data.json を DATA_URL から読み、
//   サービスごとに「使用量％・残り・リセット日時」を表示する。
// - 自動取得できるのは Muse・Grok・ChatGPT(Codex)・Google Colab（モカ側で取得を確認済み）。
//   ChatGPT(Codex) は Mac 上の Codex セッション記録から、Colab は残りCUをモカ側で取得する。
// - Tripo は Studio のクレジットが API と別会計で、Studio 残高を自動取得できる
//   公開経路がない（API残高は別プール）。代わりに1日1回、Tripo Studio 画面の
//   クレジット数をモカが確認してデータ側に手入力する（status: "manual" で届く）。
//   手入力の記録がない間は「自動取得不可」と表示する。
// - Gemini も公開APIがなく自動取得できない。Gemini の「使用量上限」ページに
//   Weekly limit の使用率とリセット日時が出るので、1日1回その画面を確認して
//   データ側に手入力する（同じく status: "manual"）。記録がない間は「自動取得不可」。
//   このスクリプト内の MANUAL に直接書く方法も残してある（データ側が優先）。
// - データが取れなかったときは「未取得」と出す。古い数字や推測の数字は出さない。

// ===== ここを書き換える: データの置き場URL =====
// モカが更新する usage-data.json のURL。空欄だと Muse も「未取得」になる。
const DATA_URL = "https://raw.githubusercontent.com/ai-apollo/usage-data/main/usage-data.json";

// ===== ここを書き換える: 手入力（任意） =====
// 自動取得できないサービスの数字を自分で置く場合だけ使う。
// 形: { usedPercent: 使用済み％, resetText: "リセット目安の表示文", updated: "記入日 M/D" }
// 使わないサービスは null のまま。
const MANUAL = {
  grok: null,
  codex: null,
  colab: null,
  tripo: null,
  gemini: null,
};

// ===== ここから下は通常いじらない =====
const WEEKDAYS = ["日", "月", "火", "水", "木", "金", "土"];
const SERVICE_ORDER = ["Muse", "grok", "codex", "colab", "tripo", "gemini"];
const SERVICE_NAMES = {
  Muse: "Claude",
  grok: "Grok",
  codex: "ChatGPT / Codex",
  colab: "Google Colab",
  tripo: "Tripo",
  gemini: "Gemini",
};

function fmtDateTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()}(${WEEKDAYS[d.getDay()]}) ${hh}:${mm}`;
}

function fmtTime(iso) {
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "";
  const hh = String(d.getHours()).padStart(2, "0");
  const mm = String(d.getMinutes()).padStart(2, "0");
  return `${d.getMonth() + 1}/${d.getDate()} ${hh}:${mm}`;
}

function bar(usedPercent) {
  const filled = Math.max(0, Math.min(10, Math.round(usedPercent / 10)));
  return "█".repeat(filled) + "░".repeat(10 - filled);
}

function percentColor(usedPercent) {
  if (usedPercent >= 80) return new Color("#c2402a");
  if (usedPercent >= 50) return new Color("#b7791f");
  return new Color("#2e7d32");
}

async function loadData() {
  if (!DATA_URL) return null;
  try {
    const req = new Request(DATA_URL);
    req.timeoutInterval = 20;
    return await req.loadJSON();
  } catch (e) {
    return null;
  }
}

function renderOkService(widget, svc, textColor, subColor) {
  const used = svc.weeklyUsedPercent;
  const title = widget.addText(`${svc.name}　週間 ${used}% 使用`);
  title.font = Font.semiboldSystemFont(13);
  title.textColor = textColor;

  const barText = widget.addText(`${bar(used)}  残り ${100 - used}%`);
  barText.font = Font.systemFont(11);
  barText.textColor = percentColor(used);

  if (svc.weeklyResetAt) {
    const subText = widget.addText(`リセット ${fmtDateTime(svc.weeklyResetAt)}`);
    subText.font = Font.systemFont(10);
    subText.textColor = subColor;
    subText.lineLimit = 1;
  }
  if (svc.extraTokensLeftText) {
    const extraText = widget.addText(`追加トークン残り ${svc.extraTokensLeftText}`);
    extraText.font = Font.systemFont(10);
    extraText.textColor = subColor;
    extraText.lineLimit = 1;
  }
  if (svc.planExpiresAt) {
    const exp = widget.addText(`現プランは ${fmtTime(svc.planExpiresAt)} で終了予定`);
    exp.font = Font.systemFont(10);
    exp.textColor = subColor;
    exp.lineLimit = 1;
  }
  if (svc.rateLimitObservedAt) {
    const obs = widget.addText(`MacのCodex記録 ${fmtTime(svc.rateLimitObservedAt)} 時点`);
    obs.font = Font.systemFont(10);
    obs.textColor = subColor;
    obs.lineLimit = 1;
  }
}

function renderBalanceService(widget, svc, textColor, subColor) {
  const title = widget.addText(`${svc.name}　${svc.balanceText}`);
  title.font = Font.semiboldSystemFont(13);
  title.textColor = textColor;
  const subText = widget.addText("コンピュートユニット（CU）残高");
  subText.font = Font.systemFont(10);
  subText.textColor = subColor;
  subText.lineLimit = 1;
}

function renderManualService(widget, svc, textColor, subColor) {
  // データ側の手入力（status: "manual"）。1日1回の画面確認で入れた値。
  if (svc.balanceText) {
    const title = widget.addText(`${svc.name}　${svc.balanceText}`);
    title.font = Font.semiboldSystemFont(13);
    title.textColor = textColor;
    if (svc.balanceNote) {
      const note = widget.addText(svc.balanceNote);
      note.font = Font.systemFont(10);
      note.textColor = subColor;
      note.lineLimit = 1;
    }
  } else if (typeof svc.weeklyUsedPercent === "number") {
    const used = svc.weeklyUsedPercent;
    const title = widget.addText(`${svc.name}　週間 ${used}% 使用`);
    title.font = Font.semiboldSystemFont(13);
    title.textColor = textColor;
    const barText = widget.addText(`${bar(used)}  残り ${100 - used}%`);
    barText.font = Font.systemFont(11);
    barText.textColor = percentColor(used);
    if (svc.weeklyResetAt) {
      const subText = widget.addText(`リセット ${fmtDateTime(svc.weeklyResetAt)}`);
      subText.font = Font.systemFont(10);
      subText.textColor = subColor;
      subText.lineLimit = 1;
    }
  }
  if (svc.manualUpdatedAt) {
    const upd = widget.addText(`手入力 ${fmtTime(svc.manualUpdatedAt)} 時点`);
    upd.font = Font.systemFont(10);
    upd.textColor = subColor;
    upd.lineLimit = 1;
  }
}

function renderUnavailableService(widget, id, svc, textColor, subColor) {
  const name = SERVICE_NAMES[id] || (svc && svc.name) || id;
  const manual = MANUAL[id];
  if (manual && typeof manual.usedPercent === "number") {
    const title = widget.addText(
      `${name}　${manual.usedPercent}% 使用（手入力${manual.updated ? " " + manual.updated : ""}）`
    );
    title.font = Font.semiboldSystemFont(13);
    title.textColor = textColor;
    const barText = widget.addText(`${bar(manual.usedPercent)}  残り ${100 - manual.usedPercent}%`);
    barText.font = Font.systemFont(11);
    barText.textColor = percentColor(manual.usedPercent);
    if (manual.resetText) {
      const subText = widget.addText(`リセット目安 ${manual.resetText}`);
      subText.font = Font.systemFont(10);
      subText.textColor = subColor;
      subText.lineLimit = 1;
    }
  } else {
    const title = widget.addText(`${name}　自動取得不可`);
    title.font = Font.systemFont(12);
    title.textColor = subColor;
  }
}

async function buildWidget() {
  const widget = new ListWidget();
  widget.backgroundColor = Color.dynamic(
    new Color("#ffffff"),
    new Color("#1c1c1e")
  );
  widget.setPadding(12, 12, 12, 12);
  const textColor = Color.dynamic(new Color("#23211d"), new Color("#f2f2f2"));
  const subColor = Color.dynamic(new Color("#6b675f"), new Color("#a8a49b"));

  const data = await loadData();

  const header = widget.addText(
    data && data.generatedAt
      ? `AIレート制限（${fmtTime(data.generatedAt)} 時点）`
      : "AIレート制限（データ未取得）"
  );
  header.font = Font.semiboldSystemFont(14);
  header.textColor = textColor;
  widget.addSpacer(6);

  const byId = {};
  if (data && Array.isArray(data.services)) {
    for (const s of data.services) byId[s.id] = s;
  }

  SERVICE_ORDER.forEach((id, idx) => {
    const svc = byId[id];
    if (svc && svc.status === "ok" && svc.balanceText) {
      renderBalanceService(widget, svc, textColor, subColor);
    } else if (svc && svc.status === "ok") {
      renderOkService(widget, svc, textColor, subColor);
    } else if (svc && svc.status === "manual") {
      renderManualService(widget, svc, textColor, subColor);
    } else if (id === "Muse" && !svc) {
      const t = widget.addText("Claude　未取得（データURL未設定または通信エラー）");
      t.font = Font.systemFont(12);
      t.textColor = subColor;
      t.lineLimit = 2;
    } else {
      renderUnavailableService(widget, id, svc, textColor, subColor);
    }
    if (idx < SERVICE_ORDER.length - 1) widget.addSpacer(5);
  });

  // 1時間ごとに更新
  const refresh = new Date();
  refresh.setHours(refresh.getHours() + 1);
  widget.refreshAfterDate = refresh;

  return widget;
}

const widget = await buildWidget();
if (config.runsInWidget) {
  Script.setWidget(widget);
} else {
  // Scriptableアプリ内でのプレビュー用（中サイズ）
  widget.presentMedium();
}
Script.complete();
