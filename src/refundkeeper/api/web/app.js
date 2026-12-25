// 환불지기 웹 화면. 서버가 준 값만 보여 주고, 금액·날짜 계산은 하지 않는다(계산은 서버 코드).
// 모든 문자열은 textContent 로만 넣는다(HTML 삽입 없음).
import {processView} from './process.js';
import {setupHagwonFlow, startUpload as startHagwonUpload} from './hagwon.js';
const $ = (selector) => document.querySelector(selector);
const start = $('#start');
const review = $('#review');
const result = $('#result');
const documents = $('#documents');
const approve = $('#approve');
const addReceipt = $('#add-receipt');
const hold = $('#hold');
const progress = $('#progress');
const error = $('#error');
const sellerMessage = $('#seller-message');
const sellerMessageBody = $('#seller-message-body');
const copySellerMessage = $('#copy-seller-message');
const sellerMessageStatus = $('#seller-message-status');
const steps = $('#steps');

const LABELS = {contract: '계약서', receipt: '영수증', notice: '해지 통보', termination_notice: '해지 요청·통지',
  message_capture: '문자·메일·채팅 캡처', registered_mail: '내용증명·배달증명',
  seller_reply: '사업자 답변', visit_log: '이용 내역', other: '그 밖의 증빙'};
const BASIS = {requested_at: '해지 요청일', arrived_at: '해지 도달일'};
const POLICY = {inclusive_end: '해지일 포함', exclusive_end: '해지일 제외'};
// 이 도구가 계산하지 않는 계약 조건 체크박스(화면 id → UserFacts 필드). 서버가 금액 대신 보류한다.
const SPECIAL_CONDITION_INPUTS = [
  ['#cond-deposit', 'receipt_includes_deposit'], ['#cond-paused', 'membership_paused'],
  ['#cond-transferred', 'membership_transferred'], ['#cond-prior-refund', 'prior_refund_received'],
  ['#cond-bundled', 'bundled_with_other_service'],
];
const MODES = {demo: '연습용(AI 없음)', cli: '구독 CLI 수동 가져오기', cli_auto: '구독 CLI 자동 추출'};
const CLI_STATE = {connected: '구독 로그인 확인', missing: 'CLI 설치 확인 필요', disabled: '자동 호출 꺼짐',
  subscription_required: '본인 구독 CLI 로그인 필요', unavailable: '연결 확인 실패', unverified: '모델 실행 미확인',
  ready: '모델 사용 가능', model_unavailable: '모델 사용 불가', timeout: '시간 초과', quota: '구독 한도 확인 필요',
  busy: '다른 호출 처리 중', invalid_response: '응답 형식 확인 필요', failed: '호출 실패', accepted: '검증 통과'};
const CLI_ROLES = {supervisor: '총괄', worker: '담당 설명', extract: '증빙 추출', review: '교차 검토', confirm: '총괄 재확인'};
const CLI_STAGES = {routing: '담당 선택', confirmation: '의도 재확인', explanation: '담당 설명', synthesis: '총괄 합성',
  judge: '근거 판정', plain: '쉬운 설명'};
const ANSWER_MODES = {template: '코드 템플릿', local: '로컬 설정 및 코드 답변',
  subscription: '구독 CLI · 검증된 근거', mixed: '구독 CLI · 일부 코드 템플릿'};
const WORKERS = {evidence: '증빙 확인', rules: '법령 근거', vendor: '사업자 산식', drafts: '문서 초안'};
const HANDOFFS = {requested: '영역 재확인 요청', candidate: '후보 반환', no_candidate: '후보 없음',
  verified: '재검증 통과', needs_confirmation: '사용자 확인 필요'};
const ROLES = {verification: '검증', extraction: '추출', supervisor: '총괄'};
let currentCase;
let options;
let shownSnapshot;
let shownVersion = '';
let latestSnapshot = null;
let priorSnapshot = null;
let cliBatch = '';
let busy = false;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function won(value) {
  if (value == null) return '확인 필요';
  const [integer, fraction] = String(value).split('.');
  const decimal = fraction?.replace(/0+$/, '');
  return `${integer.replace(/\B(?=(\d{3})+(?!\d))/g, ',')}${decimal ? `.${decimal}` : ''}원`;
}

function setStep(active) {
  const order = ['start', 'review', 'result', 'draft'];
  const index = order.indexOf(active);
  steps.querySelectorAll('li').forEach((item) => {
    const position = order.indexOf(item.dataset.step);
    item.classList.toggle('done', position < index);
    if (position === index) item.setAttribute('aria-current', 'step');
    else item.removeAttribute('aria-current');
  });
}

function section(title, ...children) {
  const details = el('details');
  details.append(el('summary', title), ...children);
  return details;
}

function keyValues(entries) {
  const dl = el('dl', undefined, 'kv');
  for (const [key, value] of entries) {
    const row = el('div');
    row.append(el('dt', key), el('dd', value));
    dl.append(row);
  }
  return dl;
}

function textList(items) {
  const ul = el('ul', undefined, 'list');
  items.forEach((item) => ul.append(el('li', item)));
  return ul;
}

function ruleDetails(rule) {
  const nodes = [];
  if ((rule.status === 'OK' || rule.reference_amount_rounded != null) && rule.formula) nodes.push(el('p', rule.formula, 'formula'));
  const inputs = Object.entries(rule.inputs ?? {});
  if (inputs.length) nodes.push(keyValues(inputs));
  if (rule.rounding_note) nodes.push(el('p', rule.rounding_note, 'hint'));
  (rule.notes ?? []).forEach((note) => nodes.push(el('p', note, 'hint')));
  if (rule.assumed_inputs?.length) nodes.push(el('p', `가정 입력 · ${rule.assumed_inputs.map((name) => FIELD_LABELS[name] ?? '가입 혜택').join(', ')}`, 'hint'));
  if (rule.missing_facts?.length) {
    nodes.push(el('p', '부족한 사실', 'subhead'), textList(rule.missing_facts.map(privacyNotice)));
  }
  if (rule.recompute_conditions?.length) {
    nodes.push(el('p', '다시 계산할 수 있는 조건', 'subhead'), textList(rule.recompute_conditions.map(privacyNotice)));
  }
  return nodes;
}

// 날짜·정책 기준별 금액 행. 비교 화면과 상세 영역이 같은 데이터를 쓴다(서버가 계산한 값만 표시, 화면에서 계산하지 않는다).
function variantRows(snapshot) {
  return [
    ...Object.entries(snapshot?.variant_amounts?.date_basis ?? {}).map(([k, v]) => [`${BASIS[k] ?? k} 기준`, v]),
    ...Object.entries(snapshot?.variant_amounts?.policy ?? {}).map(([k, v]) => [`${POLICY[k] ?? k} 정책`, v]),
  ];
}

// 차이가 난 이유는 이미 계산된 산식 후보를 한 문장으로 옮긴다. 사실로 단정하지 않는다.
function gapReason(seller) {
  if (seller?.amount == null) return '안내액이 나온 계산식을 찾지 못했어요.';
  if (seller.status === 'confirmed' && seller.stated_formula) return `사업자가 밝힌 산식(${seller.stated_formula})으로 계산하면 안내액이 나옵니다.`;
  const inputs = seller.candidates?.[0]?.inputs ?? {};
  if (inputs['이용료 기준액'] && inputs['결제액'] && inputs['이용료 기준액'] !== inputs['결제액']) {
    return `사용분을 정상가 ${won(inputs['이용료 기준액'])}으로 계산하면 안내액과 같아집니다.`;
  }
  if (seller.candidates?.length) return `${seller.candidates[0].formula} 식으로 계산하면 안내액과 같아집니다.`;
  return '안내액이 나온 계산식을 찾지 못했어요.';
}

// 날짜 기준은 화면에서 여기 한 곳에서만 알린다.
function dateBasisLine(snapshot) {
  const basis = snapshot?.result?.date_basis;
  if (!basis || snapshot.result.amount_rounded == null) return '';
  const other = basis === 'requested_at' ? 'arrived_at' : 'requested_at';
  const DAY = {requested_at: '해지를 요청한 날', arrived_at: '사업자가 받은 날'};
  const first = `${DAY[basis] ?? basis} 기준입니다.`;
  const amounts = snapshot.variant_amounts?.date_basis ?? {};
  if (amounts[other]) {
    return amounts[other] === amounts[basis] ? `${first} ${DAY[other]} 기준도 같은 금액입니다.`
      : `${first} ${DAY[other]} 기준이면 ${amounts[other]}입니다.`;
  }
  const field = other === 'arrived_at' ? snapshot.case.termination_arrived_at : snapshot.case.termination_requested_at;
  return field?.value ? first : `${first} ${DAY[other]}은 증빙에서 확인하지 못해 모릅니다.`;
}

// 금액이 달라질 수 있거나 사용자가 확인해야 하는 것(날짜 기준은 위 한 곳에서 알린다).
function checkItems(snapshot) {
  const items = [];
  const rule = snapshot?.result;
  const policy = snapshot?.variant_amounts?.policy ?? {};
  if (new Set(Object.values(policy)).size > 1) {
    items.push(`일수를 세는 방식에 따라 금액이 달라져요(${Object.entries(policy).map(([k, v]) => `${POLICY[k] ?? k} ${v}`).join(', ')}). 계약서의 일수 계산 기준을 확인해 주세요.`);
  }
  const seller = snapshot?.seller_formula;
  if (rule?.status === 'OK' && seller?.status === 'hypothesis') items.push('사업자 산식은 금액에 맞춰 본 가설이에요. 실제 계산식은 사업자에게 확인해 주세요.');
  if (rule?.status === 'OK' && seller?.status === 'unreproducible') {
    items.push(snapshot.case.vendor_refund_amount?.value == null
      ? '사업자가 안내한 금액이 있다면 그 답변을 증빙에 더해 주세요. 지금은 비교하지 않았어요.'
      : '사업자에게 안내액의 계산식을 물어 주세요.');
  }
  if (rule?.status === 'OK' && String(rule.amount_exact ?? '').match(/\.0*[1-9]/)) items.push('원 미만을 어떻게 처리하는지 확인해 주세요. 화면은 반올림한 금액이에요.');
  return items;
}

function renderComparison(snapshot) {
  const rule = snapshot?.result;
  const seller = snapshot?.seller_formula;
  const contract = snapshot?.contract_reference;
  const assumed = rule?.kind === 'assumption_based';
  const referenceOnly = rule?.kind === 'reference_only';
  const official = !assumed && rule?.status === 'OK' ? rule.amount_rounded : null;

  const reference = referenceOnly ? (rule.reference_amount_rounded ?? null) : null;
  const shown = reference ?? (assumed && rule?.status === 'OK' ? rule.amount_rounded : official);

  // 큰 숫자: 검산액(가정 기반이면 가정 계산액이라고 밝힌다)
  const value = $('#verdict-value');
  value.textContent = shown == null ? '아직 확정 전' : won(shown);
  value.className = shown == null ? 'verdict-value na' : 'verdict-value';
  $('#verdict-label').textContent = shown == null ? '검산액'
    : reference != null ? '참고용 계산값 · 행정예고안(확정·시행 전)'
    : assumed ? '현재 가정으로 계산한 금액' : referenceOnly ? '참고용 계산값' : '검산액';

  // 사업자 안내액, 차이, 차이가 난 이유. 차이는 서버가 Decimal로 계산한 문자열을 그대로 표시한다.
  const sellerAmount = seller?.amount ?? snapshot?.case.vendor_refund_amount?.value ?? null;
  // 결과가 저장되기 전(보완 질문 중)에는 안내액을 '없다'고 말하지 않는다.
  const rows = snapshot ? [['사업자 안내액', sellerAmount == null ? '증빙에서 찾지 못함' : won(sellerAmount)]] : [];
  const gap = snapshot?.seller_gap;
  if (gap != null) {
    const amount = String(gap).replace(/^-/, '');
    const who = assumed ? '가정 계산액이' : '검산액이';
    rows.push(['차이', /^0(?:\.0+)?$/.test(amount) ? '사업자 안내액과 같아요.'
      : `${won(amount)} · ${who} ${String(gap).startsWith('-') ? '더 적어요' : '더 많아요'}`]);
  }
  if (shown != null && sellerAmount != null && (gap == null || !/^-?0(?:\.0+)?$/.test(String(gap)))) rows.push(['차이가 난 이유', gapReason(seller)]);
  if (contract?.amount_rounded != null) rows.push(['계약서 문구 적용 참고값', won(contract.amount_rounded)]);
  if (reference != null) rows.push(['주의', '확정·시행 전 기준이라 법적 기준이 아니에요. 확정되면 달라질 수 있어요.']);
  else if (assumed) rows.push(['주의', '증빙 없이 말씀하신 값을 가정해 계산했어요.']);
  else if (official == null && rule?.missing_facts?.[0]) rows.push(['확정하지 않은 까닭', privacyNotice(rule.missing_facts[0])]);
  $('#amounts').replaceChildren(keyValues(rows));
  $('#difference').textContent = dateBasisLine(snapshot);

  const badge = $('#kind-badge');
  const tone = assumed ? 'warn' : referenceOnly ? '' : official != null ? 'ok' : 'danger';
  badge.className = `tag ${tone}`.trim();
  badge.textContent = assumed ? '가정 기반 결과' : referenceOnly ? '참고용 결과' : official != null ? '공식 산식으로 검산' : '확정 불가';
}

function renderDetails(snapshot) {
  const rule = snapshot?.result;
  const blocks = [];
  const seller = snapshot?.seller_formula;
  if (seller) {
    const body = [el('p', seller.detail)];
    if (seller.stated_formula) body.push(el('p', seller.stated_formula, 'formula'));
    if (seller.reproduced != null) body.push(el('p', seller.reproduced ? '공제액 일치' : '공제액 재현 불가', 'hint'));
    (seller.candidates ?? []).forEach((c) => {
      body.push(el('p', c.formula, 'formula'));
      const inputs = Object.entries(c.inputs ?? {});
      if (inputs.length) body.push(keyValues(inputs.map(([k, v]) => [k, MONEY_INPUTS.has(k) ? won(v) : v])));
    });
    blocks.push(section('사업자 안내 금액의 근거', ...body));
  }
  if (snapshot?.contract_reference) {
    const nodes = ruleDetails(snapshot.contract_reference);
    if (nodes.length) blocks.push(section('계약 문구 적용 참고값의 산식', ...nodes));
  }
  if (rule) {
    const nodes = ruleDetails(rule);
    if (nodes.length) blocks.push(section(rule.kind === 'reference_only' ? '참고용 산식과 입력값 (행정예고안)' : '공식 기준 산식과 입력값', ...nodes));
    if (rule.reference_basis) blocks.push(section('참고 금액의 출처와 한계', el('p', rule.reference_basis)));
    const variants = variantRows(snapshot);
    const deadlines = Object.entries(snapshot?.deadlines ?? {}).filter(([, info]) => info.legal_due_date);
    if (variants.length || deadlines.length) {
      const nodes = [];
      if (variants.length) nodes.push(keyValues(variants));
      deadlines.forEach(([basis, info]) => {
        nodes.push(el('p', `${BASIS[basis] ?? basis} 기준 · 반환 기한 ${info.legal_due_date} (가정 포함)`, 'subhead'));
        const notes = [...(info.assumptions ?? []), ...(info.reasons ?? [])];
        if (notes.length) nodes.push(textList(notes));
      });
      blocks.push(section('요청일·도달일 기준과 반환 기한', ...nodes));
    }
  }
  const timeline = snapshot?.timeline;
  if (timeline && (timeline.events.length || timeline.notes.length)) {
    const nodes = [];
    const dated = timeline.events.filter((event) => event.day);
    if (dated.length) nodes.push(keyValues(dated.map((event) =>
      [event.day, `${event.basis ? `[${BASIS[event.basis] ?? event.basis}] ` : ''}${event.label}${event.note ? ` — ${event.note}` : ''}`])));
    const undated = timeline.events.filter((event) => !event.day);
    if (undated.length) nodes.push(el('p', '날짜 없이 할 수 있는 일', 'subhead'),
      textList(undated.map((event) => `${BASIS[event.basis] ?? ''} ${event.label} — ${event.note}`.trim())));
    const assumptions = [...new Set(timeline.events.flatMap((event) => event.assumptions))];
    if (assumptions.length) nodes.push(el('p', '날짜 계산에 쓴 가정(확인 필요)', 'subhead'), textList(assumptions));
    if (timeline.notes.length) nodes.push(textList(timeline.notes));
    if (dated.length) {
      const link = el('a', '캘린더 파일(.ics) 내려받기', 'btn btn-ghost');
      link.href = `${casePath()}/timeline.ics?version=${encodeURIComponent(snapshot.version)}`;
      link.download = 'refundkeeper-timeline.ics';
      nodes.push(link);
    }
    blocks.push(section('환급 일정·기한 타임라인', ...nodes));
  }
  const checklist = snapshot?.checklist;
  if (checklist?.items?.length) {
    const STATUS = {secured: '확보', missing: '부족', not_applicable: '해당 없음'};
    const nodes = [keyValues(checklist.items.map((item) =>
      [item.label, `${STATUS[item.status] ?? item.status}${item.required ? ' · 필수' : ''}${item.note ? ` — ${item.note}` : ''}`]))];
    const lacking = checklist.items.filter((item) => item.status === 'missing' && item.alternatives?.length);
    lacking.forEach((item) => nodes.push(el('p', `${item.label} 대신 낼 수 있는 자료(안내일 뿐 효력 판단은 아닙니다 · 확인 필요)`, 'subhead'),
      textList(item.alternatives)));
    blocks.push(section('증빙 체크리스트', ...nodes));
  }
  const history = snapshot?.evidence_history;
  if (history?.length) {
    const ACTION = {added: '추가', replaced: '교체'};
    blocks.push(section('증빙 추가 이력(시간순)', keyValues(history.map((entry) =>
      [entry.at.replace('T', ' ').replace('+00:00', ' UTC'),
       `${ACTION[entry.action] ?? entry.action}: ${LABELS[entry.kind] ?? entry.kind} (${entry.doc_id}, ${entry.pages}쪽)`]))));
  }
  const m = snapshot?.case ?? {};
  const evidence = Object.entries(m).filter(([, field]) => field?.evidence?.length && field.status === 'confirmed');
  if (evidence.length) blocks.push(section('확정된 값의 증빙 근거', ...evidence.map(([name, field]) =>
    section(FIELD_LABELS[name] ?? name, ...evidenceNodes(field.evidence)))));
  const unsettled = Object.entries(m).filter(([, field]) => field?.evidence?.length && field.status === 'conflict');
  if (unsettled.length) blocks.push(section('값이 서로 달라 확정하지 않은 항목의 근거', ...unsettled.map(([name, field]) =>
    section(FIELD_LABELS[name] ?? name, ...evidenceNodes(field.evidence)))));
  addExtractionDetails(blocks, snapshot ?? currentCase);
  $('#details').replaceChildren(...blocks);
}

const MONEY_INPUTS = new Set(['결제액', '이용료 기준액', '이용료 공제', '위약금', '기타 공제']);

const FIELD_LABELS = {
  paid_amount: '결제액', list_price: '정상가', discounted_price: '할인가', seller_deductions: '사업자 공제 합계',
  contract_start: '이용 시작일', contract_end: '계약 종료일', first_visit: '최초 방문일',
  contract_days: '총 이용일수', contract_sessions: '총 이용횟수', used_sessions: '이용한 횟수',
  termination_requested_at: '해지 요청 일시', termination_arrived_at: '해지 도달 일시',
  termination_proof: '해지 통보 증빙', vendor_refund_amount: '사업자 안내액',
  vendor_formula_text: '사업자 산식', contract_refund_text: '계약 환불 문구',
};

function evidenceNodes(items) {
  return items.map((item) => {
    const label = LABELS[item.doc_id] ?? item.doc_id;
    // 낯선 항목 이름은 모델이 해석하고 코드가 확인한 것이라, 사용자가 원문과 대조해 볼 수 있게 표시한다.
    const basis = item.basis === 'model_label' ? ' · 라벨 해석: 모델(코드가 줄 위치 확인)' : '';
    const figure = el('figure');
    figure.append(el('blockquote', item.quote), el('figcaption', `${label} ${item.page}쪽${basis}`));
    return figure;
  });
}

function addExtractionDetails(blocks, data) {
  const fallbacks = Object.entries(data.cli_fallbacks ?? {});
  if (fallbacks.length) blocks.push(section('단일 CLI로 처리한 증빙', keyValues(fallbacks)));
  const handoffs = data.extraction_handoffs ?? [];
  if (handoffs.length) blocks.push(section('추출 에이전트 간 전달 기록', textList(handoffs.map((record) => {
    const {field, doc_id, page} = record.target;
    return `${record.round}회차 · ${ROLES[record.sender]} → ${ROLES[record.receiver]} · ${HANDOFFS[record.status]} · ${FIELD_LABELS[field] ?? field} · ${LABELS[doc_id] ?? doc_id} ${page}쪽`;
  }))));
}

function renderDrafts(snapshot, canEdit) {
  const draft = snapshot?.drafts.find(({kind}) => kind === 'seller_request');
  sellerMessageBody.value = draft?.body ?? '';
  sellerMessage.hidden = !draft;
  sellerMessageStatus.textContent = '';
  $('#drafts').hidden = !snapshot;
  $('#draft-options').hidden = !canEdit;
  $('#arrival-form').hidden = !canEdit;
  if (!snapshot) return;

  $('#guided').checked = snapshot.user_facts.consultation_guided;
  $('#certified').checked = snapshot.user_facts.want_certified_mail;
  for (const [id, field] of SPECIAL_CONDITION_INPUTS) $(id).checked = Boolean(snapshot.user_facts[field]);
  const findings = [...new Set(snapshot.draft_review?.findings.map(({message}) => message) ?? [])];
  const blocks = [];
  if (findings.length) blocks.push(el('p', '초안을 내려받기 전에 다음 항목을 확인해 주세요.', 'hint'), textList(findings));
  for (const item of snapshot.drafts) {
    const label = options.draft_labels[item.kind] ?? item.kind;
    const download = el('button', `${label} 내려받기`, 'btn btn-ghost');
    download.type = 'button';
    download.addEventListener('click', () => {
      const url = URL.createObjectURL(new Blob(['\ufeff', item.body], {type: 'text/plain;charset=utf-8'}));
      const link = el('a');
      link.href = url;
      link.download = `${item.kind}-v${item.case_version}.txt`;
      link.click();
      setTimeout(() => URL.revokeObjectURL(url), 1000);
    });
    blocks.push(section(`${label} 미리보기`, el('pre', item.body), download));
  }
  $('#draft-list').replaceChildren(...blocks);
}

// 결과 화면의 처리 과정: 이 사건에 실제로 쓴 방식과 저장된 상태만 적는다.
function caseSteps(snapshot) {
  const {mode, cli} = currentCase.extraction;
  const read = mode === 'demo' ? {actor: 'code', note: '가상 응답(모델을 부르지 않음)'}
    : {actor: 'model', note: `${MODES[mode]} · ${options.cli_labels[cli] ?? cli}`};
  return [
    {name: '개인정보 가리기 승인', actor: 'user'},
    {name: '증빙 읽기', ...read},
    {name: '읽은 값 대조', actor: 'code', note: snapshot.issues.length ? `확인할 항목 ${snapshot.issues.length}개` : '확인할 항목 없음'},
    {name: '환급액 계산', actor: 'code', status: snapshot.result.status === 'OK' ? 'found' : 'insufficient'},
    {name: '요청문 작성', actor: 'code', note: snapshot.drafts.length ? `${snapshot.drafts.length}건` : '만들지 않음'},
  ];
}

function renderSnapshot(snapshot, historical = false) {
  $('#clause-candidates').hidden = historical || currentCase.status !== 'completed'
    || !snapshot?.case.documents.some(({kind}) => kind === 'contract');
  const changed = [];
  if (!historical && snapshot && priorSnapshot && snapshot.version !== priorSnapshot.version) {
    const STATUS = {confirmed: '증빙 확인', user_stated: '가정한 입력', conflict: '충돌', missing: '미확인'};
    for (const [name, label] of Object.entries(FIELD_LABELS)) {
      const before = priorSnapshot.case[name];
      const after = snapshot.case[name];
      if (!before || !after || (before.status === after.status && before.value === after.value)) continue;
      changed.push(`${label} · ${STATUS[before.status]} → ${STATUS[after.status]}`);
    }
    if (priorSnapshot.result.amount_rounded == null && snapshot.result.amount_rounded != null) {
      changed.push('보류했던 검산을 다시 진행했습니다.');
    }
  }
  const changes = $('#supplement-changes');
  changes.replaceChildren(...(changed.length ? [section('직전 결과 이후 달라진 항목', textList(changed))] : []));
  changes.hidden = !changed.length;
  shownSnapshot = snapshot;
  $('#followup').hidden = !snapshot;
  $('#chat').hidden = !snapshot || historical;
  $('#answers').replaceChildren();
  const retryable = snapshot?.issues.some(({kind}) => ['extraction_incomplete', 'masking_unconfirmed'].includes(kind));
  renderDrafts(snapshot, Boolean(snapshot && !historical && !retryable));
  renderComparison(snapshot);
  renderDetails(snapshot);
  if (snapshot) $('#details').append(processView(caseSteps(snapshot)));
  const issues = historical ? snapshot.issues : currentCase.issues.length ? currentCase.issues : snapshot?.issues ?? [];
  const explained = new Set(issues.map(({message}) => message));   // 한 가지는 설명과 해결 방법을 한 줄로 묶어 센다
  const messages = [...new Set([...issues.map(({message, unblock}) => unblock ? `${message} ${unblock}` : message),
    ...(snapshot?.result?.missing_facts ?? []).filter((fact) => !explained.has(fact))])];
  const checks = [...messages.map(privacyNotice), ...checkItems(snapshot)];
  $('#issues').replaceChildren(...checks.map((message) => el('li', message)));
  $('#issues-title').textContent = `확인할 것 ${checks.length}가지`;
  $('#issues-wrap').hidden = checks.length === 0;
  const conditionQuestions = issues.filter(({kind}) => kind === 'ask_special_condition');
  const conditionContainer = $('#special-condition-questions');
  conditionContainer.hidden = historical || retryable || conditionQuestions.length === 0;
  conditionContainer.replaceChildren(...conditionQuestions.map(({field, message}) => {
    const row = el('div', undefined, 'configuration');
    row.append(el('p', privacyNotice(message)));
    for (const [label, present] of [['해당해요', true], ['해당 없어요', false]]) {
      const button = el('button', label, 'btn btn-ghost');
      button.type = 'button';
      button.addEventListener('click', () => void action('answer_special_condition', {condition_field: field, condition_present: present}));
      row.append(button);
    }
    return row;
  }));
  const hasReceipt = snapshot?.case.documents.some(({kind}) => kind === 'receipt');
  addReceipt.hidden = historical || !currentCase.scenario.startsWith('vendor') || hasReceipt
    || !issues.some(({field}) => field === 'paid_amount');
  hold.hidden = historical || currentCase.status !== 'interrupted' || !currentCase.issues.length;
  const depositPending = snapshot?.applicability?.reasons.some(({code}) => code === 'DEPOSIT_IN_PAID_AMOUNT');
  $('#paid-field').hidden = historical || retryable || (!depositPending && !issues.some(({field, blocking}) => field === 'paid_amount' && blocking));
  $('#paid-excludes-deposit-field').hidden = !depositPending;
  $('#paid-excludes-deposit').checked = false;
  $('#end-field').hidden = historical || retryable || !issues.some(({field, blocking}) => field === 'contract_end' && blocking);
  $('#requested-field').hidden = historical || retryable || !issues.some(({field, blocking}) => field === 'termination_requested_at' && blocking);
  for (const [field, container, input] of [
    ['paid_amount', '#paid-candidates', '#paid-amount'],
    ['contract_end', '#end-candidates', '#end-date'],
    ['termination_requested_at', '#requested-candidates', '#requested-date'],
  ]) {
    const conflict = issues.find((issue) => issue.field === field && ['conflict', 'confirm_payment_transactions'].includes(issue.kind));
    $(container).replaceChildren(...(conflict?.candidates ?? []).map(({source, value}) => {
      const choice = el('button', `${source} · ${value}`, 'btn btn-ghost');
      choice.type = 'button';
      choice.addEventListener('click', () => {
        $(input).value = value;
        $(input).focus();
      });
      return choice;
    }));
  }
  $('#period-field').hidden = historical || retryable || !issues.some(({field, blocking}) =>
    ['period_type', 'contract_days', 'contract_sessions'].includes(field) && blocking);
  // 제시된 후보 또는 사용자가 별도로 확인한 날짜를 진술로 기록한다.
  const startIssue = issues.find(({field, blocking}) => field === 'contract_start' && blocking);
  $('#start-field').hidden = historical || retryable || !startIssue;
  $('#custom-start-date').value = '';
  $('#payment-timing-confirmation').value = 'unknown';
  $('#start-choices').replaceChildren(...(startIssue?.candidates ?? []).map(({source, value}) => {
    const choice = el('button', `${source}: ${value}`, 'btn btn-ghost');
    choice.type = 'button';
    choice.addEventListener('click', () => void action('answer_field', {contract_start: value,
      payment_timing_confirmation: $('#payment-timing-confirmation').value}));
    return choice;
  }));
  $('#resume').hidden = historical || !retryable;
  $('#supplement').hidden = historical || !currentCase.can_add_evidence;
  setStep(sellerMessage.hidden ? 'result' : 'draft');
}

function renderCase(data) {
  if (currentCase?.case_id !== data.case_id) {
    resetChat();
    latestSnapshot = null;
    priorSnapshot = null;
  }
  if (data.snapshot && data.snapshot.version !== latestSnapshot?.version) {
    priorSnapshot = latestSnapshot;
    latestSnapshot = data.snapshot;
  }
  currentCase = data;
  shownVersion = '';
  $('#clause-candidate-results').replaceChildren();
  $('#supplement').hidden = !data.can_add_evidence;
  const query = new URLSearchParams({case: data.case_id, scenario: data.scenario});
  window.history.replaceState(null, '', '?' + query);
  $('#scenario').value = data.scenario;
  const engineDetails = Object.entries(data.agent_engines).map(([role, description]) => [role, privacyNotice(description)]);
  const mode = data.extraction.mode;
  const notice = data.scenario === 'upload' ? uploadModeNotice(mode) : modeNotice(mode);
  $('#case-meta').replaceChildren(el('p', MODES[mode] + ' · ' + notice, 'hint'),
    section('에이전트별 모델과 처리 방식', keyValues(engineDetails)));
  $('#case-meta').hidden = false;

  review.hidden = data.masking.length === 0;
  $('#cli-import').hidden = data.cli_docs.length === 0;
  $('#extraction-error').hidden = !data.extraction_error;
  const asking = data.fact_questions.length > 0;
  $('#fact-questions').hidden = !asking;
  result.hidden = !review.hidden || !$('#cli-import').hidden || !$('#extraction-error').hidden || asking;
  if (asking) renderFactQuestions(data.fact_questions, data.contract_pages);
  $('#extraction-error-message').textContent = privacyNotice(data.extraction_error ?? '');
  $('#manual-cli').hidden = data.extraction.mode !== 'cli_auto';
  if (!review.hidden) {
    pendingMasks = [];
    documents.replaceChildren(...data.masking.map((doc) => {
      const label = LABELS[doc.kind] ?? LABELS[doc.doc_id] ?? doc.doc_id;
      const nodes = doc.pages.flatMap((page) => [maskFigure(doc, page, label), el('pre', page.text.replaceAll('[마스킹]', '[개인정보 가림]'))]);
      // 글자를 거의 읽지 못한 쪽이 있으면 재촬영을 먼저 안내한다(조용히 다음 단계로 넘어가지 않게).
      if (doc.unreadable_notice) nodes.unshift(el('p', doc.unreadable_notice, 'hint'));
      if (doc.manual_count) {
        const clear = el('button', `직접 가린 영역 ${doc.manual_count}개 모두 지우기`, 'btn btn-ghost');
        clear.type = 'button';
        clear.addEventListener('click', () => void action('clear_manual_masks', {doc_id: doc.doc_id}));
        nodes.push(clear);
      }
      return section(label + (doc.manual_count ? ` · 직접 가림 ${doc.manual_count}개` : ''), ...nodes);
    }));
    updateManualControls();
  } else {
    pendingMasks = [];
    documents.replaceChildren();
    updateManualControls();
  }

  const nextBatch = data.cli_docs.map(({fingerprint}) => fingerprint).join(':');
  if (cliBatch !== data.case_id + ':' + nextBatch) $('#cli-results').reset();
  cliBatch = data.case_id + ':' + nextBatch;
  if (!$('#cli-import').hidden) {
    $('#cli-bundle').href = casePath() + '/cli-bundle';
    $('#primary-label').textContent = '1차 추출 JSON · ' + options.cli_labels[data.extraction.cli] + ' · extraction-request.txt';
    const reviewer = data.extraction.review_cli;
    $('#review-label').textContent = '교차 검토 JSON · ' + (options.cli_labels[reviewer] ?? '') + ' · review-request.txt';
    $('#review-result').hidden = !reviewer;
    $('#fallback-options').hidden = !reviewer;
  }

  if (result.hidden) {
    shownSnapshot = null;
    renderDrafts(null, false);
    $('#followup').hidden = true;
    setStep('review');
    $(!review.hidden ? '#review-title' : !$('#cli-import').hidden ? '#cli-title' : asking ? '#fact-questions-title' : '#extraction-error-title').focus();
    return;
  }

  const history = $('#history');
  history.replaceChildren(new Option('현재 사건', ''), ...[...data.versions].reverse().map(
    (version) => new Option('버전 ' + version, version)));
  $('#history-options').hidden = data.versions.length === 0;
  renderSnapshot(data.snapshot);
  $('#result-title').focus();
}

// 서버 안내문은 화면에 표시할 때만 용어를 바꾼다.
function privacyNotice(text) {
  return text.replaceAll('마스킹본', '개인정보를 가린 사본')
    .replaceAll('마스킹된', '개인정보를 가린')
    .replaceAll('마스킹할', '개인정보를 가릴')
    .replaceAll('마스킹을', '개인정보 가리기를')
    .replaceAll('마스킹', '개인정보 가리기');
}

function modeNotice(mode) {
  return privacyNotice(options.extraction_notices[mode]);
}

// 사용자가 올린 증빙에는 가상 사건용 문구("가상 문서 사본")를 쓰지 않는다: 실제 개인정보가 전송될 수 있다.
function uploadModeNotice(mode) {
  return privacyNotice(options.upload_extraction_notices[mode]);
}

// 적용 요건 확인 질문: 코드가 정한 사유 코드별로 필요한 입력 칸만 보여 준다.
// 계약 문서가 여러 개면 문서별로 전체 쪽수를 받는다(하나일 때는 기존 입력칸을 쓴다).
function renderContractPages(contractPages) {
  const several = contractPages.length > 1;
  $('label[for="fact-total-pages"]').hidden = several;
  $('#fact-total-pages').hidden = several;
  $('#fact-pages-docs').replaceChildren(...(several ? contractPages.map((doc, index) => {
    const input = el('input');
    Object.assign(input, {type: 'number', min: 1, max: 200, step: 1, inputMode: 'numeric'});
    input.dataset.docId = doc.doc_id;
    if (doc.ocr_total_pages) input.value = doc.ocr_total_pages;
    const label = el('label', `계약 문서 ${index + 1}의 전체 쪽수 (올린 쪽: ${doc.reviewed_pages.join(', ') || '없음'})`);
    const row = el('div');
    row.append(label, input);
    return row;
  }) : []));
}

function renderFactQuestions(questions, contractPages = []) {
  renderContractPages(contractPages);
  const codes = new Set(questions.map((question) => question.code));
  $('#fact-question-list').replaceChildren(...questions.map((question) => el('li', question.message)));
  $('#fact-absence').hidden = !codes.has('AGREEMENT_ABSENCE_UNCONFIRMED');
  $('#fact-term').hidden = !codes.has('TERM_UNKNOWN');
  $('#fact-pages').hidden = !(codes.has('CONTRACT_PAGES_INCOMPLETE') || codes.has('PAGE_COUNT_CONFLICT'));
  $('#answer-facts').hidden = $('#fact-absence').hidden && $('#fact-term').hidden && $('#fact-pages').hidden;
}

function renderMode() {
  if (!options) return;
  const mode = $('#mode').value;
  $('#cli-options').hidden = mode !== 'cli';
  $('#review-options').hidden = !$('#review-cli').checked;
  $('#extraction-notice').textContent = modeNotice(mode);
}

function casePath(scenario = currentCase.scenario, id = currentCase.case_id) {
  return '/demo/cases/' + encodeURIComponent(scenario) + '/' + encodeURIComponent(id);
}

async function fetchData(path, body) {
  const init = body === undefined ? {} : {
    method: 'POST', headers: {'Content-Type': 'application/json'}, body: JSON.stringify(body),
  };
  // 모델 사용 동의 체크박스 상태를 매 요청에 실어 보낸다(서버가 동의 없는 모델 호출을 막는다).
  const headers = {...init.headers, 'X-Model-Consent': $('#model-consent')?.checked ? '1' : '0'};
  const response = await fetch(path, {...init, headers, cache: 'no-store'});
  if (!response.ok) {
    const {detail} = await response.json().catch(() => ({}));
    const failure = new Error(typeof detail === 'string' ? detail : '요청을 처리하지 못했습니다.');
    failure.status = response.status;
    throw failure;
  }
  return response.json();
}

async function run(task, recover = null) {
  if (busy) return;
  busy = true;
  const controls = [...document.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled), textarea:not(:disabled)')];
  controls.forEach((control) => { control.disabled = true; });
  error.textContent = '';
  progress.textContent = '사건 자료를 확인하는 중입니다.';
  try {
    await task();
  } catch (failure) {
    error.textContent = failure.status ? privacyNotice(failure.message) : '서버 응답을 확인할 수 없어요. 연결 상태를 확인해 주세요.';
    if (recover && (!failure.status || failure.status === 409 || failure.status >= 500)) {
      try {
        renderCase(await fetchData(recover));
        error.textContent += ' 서버에서 현재 사건 상태를 다시 불러왔습니다.';
      } catch {
        error.textContent += ' 화면을 새로고침해 사건 상태를 먼저 확인해 주세요.';
      }
    }
  } finally {
    progress.textContent = '';
    controls.forEach((control) => { control.disabled = false; });
    busy = false;
  }
}

// ---------- 직접 가리기: 이미지 위에서 끌어 영역을 그리고, 모아서 한 번에 서버에 보낸다(재확인 횟수를 아끼려고).
// 좌표는 이미지의 원래 픽셀 기준이며 서버가 이미지 안에 있는지 검증한다. 새 지문을 다시 확인해야 계속할 수 있다.
let pendingMasks = [];

function updateManualControls() {
  const count = pendingMasks.length;
  $('#manual-mask-apply').hidden = count === 0;
  $('#manual-mask-apply').textContent = `그린 영역 ${count}개 가리기`;
  $('#manual-mask-undo').hidden = count === 0;
  approve.disabled = count > 0;   // 그린 영역을 적용하기 전에는 승인할 수 없다(승인 대상 지문이 바뀌기 때문)
}

function maskFigure(doc, page, label) {
  const figure = el('figure');
  const frame = el('div', undefined, 'mask-frame');
  const img = el('img');
  img.alt = '개인정보를 가린 ' + label + ' ' + page.page + '쪽';
  img.src = 'data:image/png;base64,' + page.image_base64;
  img.draggable = false;
  const layer = el('div', undefined, 'mask-layer');
  const draw = (rect) => {
    const box = el('div', undefined, 'mask-box');
    box.style.left = (rect.x0 / img.naturalWidth * 100) + '%';
    box.style.top = (rect.y0 / img.naturalHeight * 100) + '%';
    box.style.width = ((rect.x1 - rect.x0) / img.naturalWidth * 100) + '%';
    box.style.height = ((rect.y1 - rect.y0) / img.naturalHeight * 100) + '%';
    layer.append(box);
    return box;
  };
  let origin = null;
  let live = null;
  const point = (event) => {
    const bounds = img.getBoundingClientRect();
    const scaleX = img.naturalWidth / bounds.width;
    const scaleY = img.naturalHeight / bounds.height;
    return {x: Math.min(Math.max((event.clientX - bounds.left) * scaleX, 0), img.naturalWidth),
      y: Math.min(Math.max((event.clientY - bounds.top) * scaleY, 0), img.naturalHeight)};
  };
  layer.addEventListener('pointerdown', (event) => {
    if (!img.naturalWidth) return;
    origin = point(event);
    live = draw({x0: origin.x, y0: origin.y, x1: origin.x, y1: origin.y});
    layer.setPointerCapture(event.pointerId);
  });
  layer.addEventListener('pointermove', (event) => {
    if (!origin) return;
    const now = point(event);
    const rect = {x0: Math.min(origin.x, now.x), y0: Math.min(origin.y, now.y), x1: Math.max(origin.x, now.x), y1: Math.max(origin.y, now.y)};
    live.style.left = (rect.x0 / img.naturalWidth * 100) + '%';
    live.style.top = (rect.y0 / img.naturalHeight * 100) + '%';
    live.style.width = ((rect.x1 - rect.x0) / img.naturalWidth * 100) + '%';
    live.style.height = ((rect.y1 - rect.y0) / img.naturalHeight * 100) + '%';
  });
  layer.addEventListener('pointerup', (event) => {
    if (!origin) return;
    const now = point(event);
    const bbox = [Math.min(origin.x, now.x), Math.min(origin.y, now.y), Math.max(origin.x, now.x), Math.max(origin.y, now.y)]
      .map((value) => Math.round(value));
    origin = null;
    if (bbox[2] - bbox[0] < 4 || bbox[3] - bbox[1] < 4) {   // 클릭만 했거나 너무 작은 영역은 버린다
      live.remove();
      return;
    }
    live.dataset.pending = '1';
    pendingMasks.push({manual: {doc_id: doc.doc_id, page: page.page, bbox}, box: live});
    updateManualControls();
  });
  layer.addEventListener('pointercancel', () => {
    origin = null;
    live?.remove();
  });
  frame.append(img, layer);
  figure.append(frame, el('figcaption', label + ' ' + page.page + '쪽 · 가려지지 않은 곳을 끌어서 직접 가릴 수 있어요'));
  return figure;
}

function action(name, extra = {}) {
  const path = casePath();
  return run(async () => renderCase(await fetchData(path, {action: name, ...extra})), path);
}

function fingerprints(docs) {
  return Object.fromEntries(docs.map(({doc_id, fingerprint}) => [doc_id, fingerprint]));
}

function cliJson(selector) {
  return $(selector).value.trim().replace(/^\x60{3}[^\n]*\n([\s\S]*?)\x60{3}$/, '$1').trim();
}

function importCli(fallback = null) {
  const primary = fallback === 'review' ? null : cliJson('#primary-output');
  const secondary = currentCase.extraction.review_cli && fallback !== 'primary' ? cliJson('#review-output') : null;
  if (primary === '' || secondary === '') {
    error.textContent = '선택한 역할별 CLI 결과를 모두 붙여넣어 주세요.';
    return;
  }
  return action('import_cli', {fingerprints: fingerprints(currentCase.cli_docs),
    cli_output: primary, cli_review_output: secondary, cli_fallback: fallback});
}

function renderAnswers(response) {
  const blocks = [];
  if (response.mode) blocks.push(el('p', ANSWER_MODES[response.mode] ?? response.mode, 'hint'));
  if (response.summary) blocks.push(el('p', response.summary));
  if (response.message) blocks.push(el('p', privacyNotice(response.message), 'hint'));
  if (response.failed_workers.length) {
    const failed = response.failed_workers.map((worker) => WORKERS[worker]).join(', ');
    blocks.push(el('p', failed + ' 답변을 가져오지 못했습니다. 질문을 다시 제출할 수 있습니다.', 'hint'));
  }
  for (const answer of response.answers) {
    const rows = [el('p', answer.detail, 'answer-detail')];
    if (answer.plain) {
      const plain = el('div', undefined, 'plain');
      plain.append(el('strong', 'AI가 쉽게 풀어 쓴 설명'), el('span', answer.plain));
      rows.push(plain);
    }
    if (answer.explanation_mode && response.mode !== 'template') {
      rows.unshift(el('p', answer.explanation_mode === 'subscription' ? '구독 CLI 설명 구성' : '코드 템플릿', 'hint'));
    }
    if (answer.status === 'needs_confirmation') rows.unshift(el('p', '확인 필요', 'hint'));
    rows.push(...evidenceNodes(answer.evidence));
    for (const source of answer.sources) {
      const contents = [el('blockquote', source.excerpt)];
      if (/^https?:\/\//i.test(source.source_url)) {
        const link = el('a', '등록된 원문 열기');
        link.href = source.source_url;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        contents.push(link);
      }
      rows.push(section(source.section + ' · ' + source.version, ...contents));
    }
    for (const draft of answer.drafts) rows.push(section(options.draft_labels[draft.kind] ?? draft.kind, el('pre', draft.body)));
    const worker = section(WORKERS[answer.worker], ...rows);
    worker.open = true;
    blocks.push(worker);
  }
  if (response.model_trace?.length) blocks.push(section('담당별 모델 실행 기록', textList(response.model_trace.map((step) =>
    [CLI_STAGES[step.stage], WORKERS[step.worker], options.cli_labels[step.provider], step.model,
      CLI_STATE[step.outcome] ?? step.outcome].filter(Boolean).join(' · ')))));
  if (response.steps?.length) blocks.push(processView(response.steps));
  $('#answers').replaceChildren(...blocks);
}

function renderCliStatus(data, selectDefault = false) {
  const states = Object.entries(data.providers);
  $('#cli-status').textContent = states.map(([provider, state]) =>
    `${options.cli_labels[provider]} · ${CLI_STATE[state] ?? state}`).join(' / ');
  $('#check-cli-models').hidden = !states.some(([, state]) => state === 'connected');
  const roles = Object.entries(data.roles).map(([role, routes]) => [
    CLI_ROLES[role], routes.map(({model, status}) => `${model} · ${CLI_STATE[status] ?? status}`).join(' / ') || '설정 확인 필요',
  ]);
  $('#cli-model-status').replaceChildren(keyValues(roles));
  const clauseAvailable = data.roles.worker.some(({status}) => ['ready', 'unverified'].includes(status));
  $('#find-clause-candidates').disabled = !clauseAvailable;
  $('#clause-candidate-notice').textContent = clauseAvailable
    ? '가리기를 승인한 계약서 텍스트만 보냅니다. 후보의 위치와 의미는 계약서 원본으로 확인해 주세요.'
    : '구독 CLI 연결이 없어 자동 후보 찾기를 사용할 수 없습니다. 기존 문구 탐지는 일부 조항을 놓칠 수 있으니 계약서 원본을 확인해 주세요.';
  const mode = $('#mode');
  const automatic = mode.querySelector('[value="cli_auto"]');
  automatic.disabled = data.default_mode !== 'cli_auto';
  if (selectDefault || (automatic.disabled && mode.value === 'cli_auto')) mode.value = data.default_mode;
  renderMode();
  renderConsent();
  renderUploadMode();
}

// 동의가 없으면 모델을 쓰는 선택지를 잠그고 가상 대역으로 되돌린다.
function renderConsent() {
  const agreed = $('#model-consent').checked;
  const automatic = $('#mode').querySelector('[value="cli_auto"]');
  automatic.disabled = !agreed || automatic.disabled;
  if (!agreed && $('#mode').value === 'cli_auto') $('#mode').value = 'demo';
  if (!agreed) $('#chat-model').hidden = true;
  else if (chatPreview) $('#chat-model').hidden = !chatPreview.model_available;
  renderMode();
  renderUploadMode();
}
$('#model-consent').addEventListener('change', () => void run(async () =>
  renderCliStatus(await fetchData('/demo/cli-status'), $('#model-consent').checked)));

start.addEventListener('change', renderMode);

// ---- 내 자료로 시작하기: 올린 이미지는 서버가 만든 임시 폴더에만 두고, 사건이 끝나면 서버가 지운다.
const UPLOAD_KINDS = {contract: '계약서·약관', receipt: '영수증·결제 내역', termination_notice: '해지 요청·통지',
  message_capture: '문자·메일·채팅 캡처', registered_mail: '내용증명·배달증명 등 우편 서류',
  seller_reply: '사업자 답변', other: '그 밖의 자료'};
let uploadId = null;
let uploadDocs = [];
let uploadNeedsReset = false;

async function sendImage(path, file) {
  const response = await fetch(path, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file});
  if (!response.ok) {
    const {detail} = await response.json().catch(() => ({}));
    const failure = new Error(typeof detail === 'string' ? detail : '파일을 올리지 못했습니다.');
    failure.status = response.status;
    throw failure;
  }
  return response.json();
}

function renderUploadList() {
  $('#upload-list').replaceChildren(...uploadDocs.map((doc) => el('li', `${UPLOAD_KINDS[doc.kind]} · ${doc.pages}쪽`)));
  $('#upload-reset').hidden = uploadDocs.length === 0 && !uploadNeedsReset;
  $('#upload-start').disabled = uploadDocs.length === 0 || uploadNeedsReset;
  $('#upload-add').disabled = uploadNeedsReset;
}

function renderUploadMode() {
  const automatic = $('#upload-mode').querySelector('[value="cli_auto"]');
  const allowed = $('#model-consent').checked && !$('#mode').querySelector('[value="cli_auto"]').disabled;
  const menu = $('#upload-mode');
  if (allowed && automatic.disabled) menu.value = 'cli_auto';
  automatic.disabled = !allowed;
  if (!allowed && menu.value === 'cli_auto') menu.value = 'codex';
  $('#upload-notice').textContent = options ? uploadModeNotice(menu.value === 'cli_auto' ? 'cli_auto' : 'cli') : '';
}

// 학원을 고르면 업로드 폼을 학원 증빙에 맞게 바꾼다(헬스장 전용 입력과 추출 방식 선택은 숨긴다).
const ACADEMY_KIND_LABELS = {contract: '수강신청서·계약서', receipt: '교습비 영수증·결제 내역', termination_notice: '환불 요청 기록',
  seller_reply: '학원 답변', other: '출석부·시간표 등'};
const defaultKindLabels = new Map([...$('#upload-kind').options].map((option) => [option.value, option.textContent]));
function applyAcademyUploadForm(academy) {
  [...$('#upload-kind').options].forEach((option) => {
    const label = academy ? ACADEMY_KIND_LABELS[option.value] : defaultKindLabels.get(option.value);
    option.hidden = academy && !label;
    option.disabled = academy && !label;
    if (label) option.textContent = label;
  });
  if ($('#upload-kind').selectedOptions[0]?.disabled) $('#upload-kind').value = 'contract';
  for (const node of [$('#upload-form details.configuration'), $('label[for="upload-mode"]'), $('#upload-mode'), $('#upload-notice')]) {
    node.hidden = academy;
  }
  $('#upload-start').textContent = academy ? '개인정보 가리기 확인으로 넘어가기' : '가리기 확인으로 넘어가기';
}

function renderIndustryNotice() {
  const notices = {
    '': '업종을 모르셔도 시작할 수 있어요. 업종이 확인되지 않으면 계산을 보류하고 알려 달라고 안내해요.',
    gym: '헬스장은 체육시설법 시행령 별표 3의2를 기준으로 계산해요. 이용 기간, 결제 금액, 이용 횟수는 올려 주신 증빙에서 읽고 코드가 계산해요.',
  };
  $('#industry-notice').textContent = notices[$('#fact-industry').value] ?? '';
  const academy = $('#fact-industry').value === 'academy' && hagwonConfig;
  $('#hagwon-panel').hidden = !academy;
  applyAcademyUploadForm(Boolean(academy));
  if (academy) {
    $('#hagwon-scope').textContent = hagwonConfig.scope_notice;
    $('#hagwon-disclaimer').textContent = hagwonConfig.disclaimer;
  }
}

// 학원 기능이 서버에서 켜진 경우에만 '학원' 옵션을 선택 가능하게 한다. 꺼져 있으면 경로가 없어 404이고 화면은 그대로다.
let hagwonConfig = null;
async function setupHagwon() {
  try {
    const response = await fetch('/api/hagwon/config');
    if (!response.ok) return;
    const config = await response.json();
    if (!config.enabled) return;
    hagwonConfig = config;
    const option = [...$('#fact-industry').options].find((o) => o.disabled && o.textContent.startsWith('학원·수강권'));
    if (option) { option.disabled = false; option.value = 'academy'; option.textContent = '학원·교습소 (제한 범위 지원)'; }
    void setupHagwonFlow();
  } catch { /* 학원 기능 없음: 기존 화면 유지 */ }
}

// run() 이 끝난 뒤(버튼이 다시 풀린 뒤) 목록과 버튼 상태를 맞춘다.
function afterRun(update) {
  setTimeout(function wait() { if (busy) setTimeout(wait, 50); else update(); }, 50);
}

async function uploadDocument(batch, kind, files) {
  let docId = null;
  try {
    for (const file of files) {
      const query = new URLSearchParams({kind, ...(docId ? {doc_id: docId} : {})});
      docId = (await sendImage(`/demo/uploads/${batch}/pages?${query}`, file)).doc_id;
    }
  } catch (failure) {
    if (docId) {
      const removed = await fetch(`/demo/uploads/${batch}/documents/${docId}`, {method: 'DELETE'}).catch(() => null);
      if (!removed?.ok) {
        // 정리 실패한 업로드는 사건으로 보내지 않는다. 기존 목록과 서버가 다를 수 있다.
        if (batch === uploadId) uploadNeedsReset = true;
        throw new Error('문서 일부를 정리하지 못했어요. 올린 자료를 초기화하고 다시 올려 주세요.');
      }
    }
    throw failure;
  }
  return docId;
}

$('#upload-mode').addEventListener('change', renderUploadMode);
$('#fact-industry').addEventListener('change', renderIndustryNotice);
// 보조 OCR 이 없으면 올리기 전에 한 줄로 알린다. 확인에 실패해도 업로드는 그대로 둔다.
fetch('/api/industry/ocr').then((response) => (response.ok ? response.json() : null)).then((status) => {
  $('#ocr-notice').textContent = status?.notice ?? '';
  $('#ocr-notice').hidden = !status?.notice;
}).catch(() => {});
renderIndustryNotice();
$('#upload-add').addEventListener('click', () => {
  if (uploadNeedsReset) return;
  const files = [...$('#upload-files').files];
  if (!files.length) { error.textContent = '올릴 이미지를 먼저 골라 주세요.'; return; }
  const kind = $('#upload-kind').value;
  void run(async () => {
    if (!uploadId) uploadId = (await fetchData('/demo/uploads', {})).upload_id;
    const docId = await uploadDocument(uploadId, kind, files);
    uploadDocs.push({doc_id: docId, kind, pages: files.length});
    $('#upload-files').value = '';
  });
  afterRun(renderUploadList);
});
// 사건 전체 삭제: 두 번 눌러야 지운다(첫 클릭은 확인 문구로 바뀐다). 삭제 뒤에는 시작 화면으로 돌아간다.
$('#delete-case').addEventListener('click', (event) => {
  const button = event.currentTarget;
  if (!button.dataset.armed) {
    button.dataset.armed = '1';
    button.textContent = '정말 삭제할까요? 한 번 더 누르면 지워져요';
    return;
  }
  void run(async () => {
    const response = await fetch(casePath(), {method: 'DELETE'});
    if (!response.ok) throw new Error('사건을 지우지 못했어요.');
    location.reload();
  });
});
$('#upload-reset').addEventListener('click', () => {
  void run(async () => {
    if (uploadId) {
      const response = await fetch(`/demo/uploads/${uploadId}`, {method: 'DELETE'});
      if (!response.ok) throw new Error('올린 자료를 지우지 못했어요. 다시 시도해 주세요.');
    }
    uploadId = null;
    uploadDocs = [];
    uploadNeedsReset = false;
  });
  afterRun(renderUploadList);
});
// 업종 확인: 올린 증빙의 단서(규칙 기반, 모델 호출 없음)로 후보를 보여 주고, 사용자가 확인해야 분석 경로가 정해진다.
function withRo(word) {
  // 받침이 없거나 ㄹ 받침이면 '로', 그 밖에는 '으로'
  const final = (word.charCodeAt(word.length - 1) - 0xac00) % 28;
  return `${word}${final === 0 || final === 8 ? '로' : '으로'}`;
}

const GUESS_LABEL = {gym: '헬스장', pilates: '필라테스', yoga: '요가', other_sports: '그 밖의 체육시설', academy: '학원·교습소'};
const GUESS_VALUE = {gym: 'gym', academy: 'academy'};
// 확인 상태는 업로드 ID·고른 업종·올린 증빙 목록이 모두 같을 때만 유효하다. 하나라도 바뀌면 다시 확인한다.
let checkedKey = null;
let guessing = false;
const confirmKey = () => JSON.stringify([uploadId, $('#fact-industry').value, uploadDocs.map((d) => [d.doc_id, d.kind, d.pages])]);
$('#fact-industry').addEventListener('change', () => { checkedKey = null; $('#industry-guess').hidden = true; });
async function industryConfirmed() {
  if (guessing) return false;   // 추정이 끝나기 전의 중복 제출은 무시한다
  if (checkedKey === confirmKey()) return true;
  guessing = true;
  try { return await confirmIndustry(); } finally { guessing = false; }
}
async function confirmIndustry() {
  if (!uploadId || !uploadDocs.length) return false;   // 기다리는 사이 증빙이 모두 지워졌으면 진행하지 않는다
  const selected = $('#fact-industry').value;
  const panel = $('#industry-guess');
  panel.hidden = true;
  const requested = confirmKey();   // 요청을 보낼 때의 업로드·업종·증빙 목록. 응답이 왔을 때 달라졌으면 그 응답은 버린다
  let guess;
  try {
    guess = await fetchData('/api/industry/guess', {upload_id: uploadId, selected_industry: selected || null});
  } catch {
    if (confirmKey() !== requested) return confirmIndustry();   // 기다리는 사이 바뀌었으면 새 상태로 다시 확인한다
    if (selected) return true;   // 미리 추정하지 못해도(OCR 없음·네트워크 오류 등) 사용자가 고른 업종대로 진행한다(확인 상태는 저장하지 않아 다음에 다시 시도한다)
    $('#industry-guess-text').textContent = '업종을 미리 추정하지 못했어요(문서를 읽는 OCR을 쓸 수 없거나 연결에 문제가 있어요). 위에서 업종을 직접 골라 주세요.';
    $('#industry-guess-list').replaceChildren();
    $('#industry-guess-keep').hidden = true;
    panel.hidden = false;
    return false;
  }
  if (confirmKey() !== requested) return confirmIndustry();     // 늦게 온 이전 응답(업종·증빙이 바뀌기 전)은 폐기하고 다시 확인한다
  if (guess.candidates.some(c => ['pilates','yoga','other_sports'].includes(c.industry))) {
    $('#industry-guess-text').textContent = '지원 범위 밖의 체육시설 단서가 있어 분석을 멈췄어요. 헬스장·PT 또는 학원·교습소 계약의 증빙만 올려 주세요.';
    $('#industry-guess-list').replaceChildren();
    $('#industry-guess-keep').hidden = true;
    panel.hidden = false;
    return false;
  }
  let proceeded = false;
  // 추천·유지 버튼은 사용자의 선택이다. 누르는 순간 요청 때와 상태가 같았을 때만(기다리는 사이 입력이 바뀌지 않았을 때만) 선택을 적용하고,
  // 적용한 뒤의 상태로 확인 키를 저장해 정확히 한 번만 다음 단계로 제출한다. 이미 처리했거나 상태가 달라졌으면 아무것도 하지 않는다.
  const choose = (apply) => {
    if (proceeded || confirmKey() !== requested) { panel.hidden = true; return; }
    proceeded = true;
    apply();
    finish();
  };
  const finish = () => { checkedKey = confirmKey(); panel.hidden = true; $('#upload-form').requestSubmit(); };
  const quoteOf = (candidate) => candidate.matched.slice(0, 2).map((m) => `"${m.quote}"`).join(', ');
  const choices = guess.candidates.filter((c) => GUESS_VALUE[c.industry] !== 'academy' || hagwonConfig).map((c) => {
    const button = el('button', `${withRo(GUESS_LABEL[c.industry])} 분석하기`, 'btn btn-primary');
    button.type = 'button';
    button.onclick = () => choose(() => { $('#fact-industry').value = GUESS_VALUE[c.industry]; renderIndustryNotice(); });
    const item = el('li');
    item.append(button, el('span', ` 증빙 속 근거: ${quoteOf(c)}`, 'muted'));
    return item;
  });
  const keep = $('#industry-guess-keep');
  keep.hidden = true;
  if (!selected && !choices.length) {
    $('#industry-guess-text').textContent = '증빙에서 업종을 알려 주는 표현을 찾지 못했어요. 위에서 업종을 직접 골라 주세요.';
    $('#industry-guess-list').replaceChildren();
    panel.hidden = false;
    return false;
  }
  if (!selected) {
    $('#industry-guess-text').textContent = guess.ambiguous
      ? '여러 업종으로 읽히는 표현이 있어요. 맞는 업종을 직접 골라 주세요. 환불지기가 업종을 대신 정하지 않아요.'
      : '증빙의 표현으로 볼 때 아래 업종일 수 있어요. 맞으면 눌러서 그 업종으로 분석해요.';
    $('#industry-guess-list').replaceChildren(...choices);
    panel.hidden = false;
    return false;
  }
  if (guess.conflict) {
    $('#industry-guess-text').textContent = `고르신 업종과 다른 표현이 증빙에서 보여요. ${guess.conflict.message ?? '다시 확인해 주세요.'}`;
    $('#industry-guess-list').replaceChildren(...choices);
    keep.hidden = false;
    keep.onclick = () => choose(() => {});
    panel.hidden = false;
    return false;
  }
  checkedKey = requested;
  return true;
}

$('#upload-form').addEventListener('submit', async (event) => {
  event.preventDefault();
  if (!uploadId || !uploadDocs.length || uploadNeedsReset) return;
  if (!(await industryConfirmed())) return;
  if ($('#fact-industry').value === 'academy') {   // 학원은 헬스장 그래프가 아니라 서버의 학원 전용 흐름(마스킹 승인 → 읽기 → 계산)으로 보낸다
    const sent = uploadId;
    void startHagwonUpload(sent).then((started) => {
      if (started) { uploadId = null; uploadDocs = []; renderUploadList(); }   // 서버가 원본을 넘겨받았다
    });
    return;
  }
  const mode = $('#upload-mode').value;
  const operator = $('#fact-operator').value;
  const body = {
    upload_id: uploadId,
    extraction: mode === 'cli_auto' ? {mode} : {mode: 'cli', cli: mode},
    facts: {
      industry: $('#fact-industry').value || null,
      seller_is_sports_facility_operator: operator === '' ? null : operator === 'true',
      return_reason: $('#fact-reason').value,
      user_declares_all_pages_submitted: $('#fact-all-pages').checked,
    },
  };
  void run(async () => {
    renderCase(await fetchData('/demo/cases/upload', body));
    uploadId = null;          // 이후 원본의 삭제는 서버가 맡는다
    uploadDocs = [];
  });
  afterRun(renderUploadList);
});
function renderSupplementKind() {
  $('#supplement-pages-label').hidden = $('#supplement-kind').value !== 'contract';
}

$('#supplement-kind').addEventListener('change', renderSupplementKind);
$('#supplement-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const form = event.currentTarget;
  const files = [...$('#supplement-files').files];
  if (!currentCase?.can_add_evidence || !files.length) return;
  const kind = $('#supplement-kind').value;
  const allPages = kind === 'contract' && $('#supplement-pages').checked;
  const path = casePath();
  void run(async () => {
    const batch = (await fetchData('/demo/uploads', {})).upload_id;
    try {
      await uploadDocument(batch, kind, files);
      renderCase(await fetchData(path + '/evidence', {upload_id: batch, all_contract_pages_submitted: allPages}));
      form.reset();
      renderSupplementKind();
    } catch (failure) {
      await fetch(`/demo/uploads/${batch}`, {method: 'DELETE'}).catch(() => {});
      throw failure;
    }
  }, path);
});
renderUploadList();
start.addEventListener('submit', (event) => {
  event.preventDefault();
  const {scenario, mode, cli, cli_model, review_cli_model} = Object.fromEntries(new FormData(start));
  const body = {mode};
  if (mode === 'cli') {
    body.cli = cli;
    body.cli_model = cli_model.trim();
    if ($('#review-cli').checked) {
      body.review_cli = Object.keys(options.cli_labels).find((provider) => provider !== cli);
      body.review_cli_model = review_cli_model.trim();
    }
  }
  void run(async () => renderCase(await fetchData('/demo/cases/' + encodeURIComponent(scenario), body)));
});
approve.addEventListener('click', () => {
  if (pendingMasks.length) return;   // 그린 영역을 적용하기 전에는 승인할 수 없다
  return void action('approve_masking', {fingerprints: fingerprints(currentCase.masking)});
});
$('#manual-mask-apply').addEventListener('click', () =>
  void action('add_manual_mask', {manual_masks: pendingMasks.map(({manual}) => manual)}));
$('#manual-mask-undo').addEventListener('click', () => {
  pendingMasks.pop()?.box.remove();
  updateManualControls();
});
addReceipt.addEventListener('click', () => void action('add_receipt'));
hold.addEventListener('click', () => void action('hold'));
document.querySelectorAll('.defer:not(#manual-cli)').forEach((button) => button.addEventListener('click', () => void action('hold')));
$('#manual-cli').addEventListener('click', () => void action('use_manual_cli'));
$('#answer-facts').addEventListener('click', () => {
  const body = {};
  if (!$('#fact-absence').hidden && $('#fact-no-refund-clause').checked) body.confirmed_no_refund_clause = true;
  if (!$('#fact-pages').hidden) {
    const pages = Number($('#fact-total-pages').value);
    if (Number.isInteger(pages) && pages >= 1 && pages <= 200) body.declared_total_pages = pages;
    const perDoc = {};
    document.querySelectorAll('#fact-pages-docs input').forEach((input) => {
      const total = Number(input.value);
      if (Number.isInteger(total) && total >= 1 && total <= 200) perDoc[input.dataset.docId] = total;
    });
    if (Object.keys(perDoc).length) body.declared_pages_by_doc = perDoc;
  }
  if (!$('#fact-term').hidden) {
    if ($('#fact-contract-start').value) body.contract_start = $('#fact-contract-start').value;
    if ($('#fact-contract-end').value) body.contract_end = $('#fact-contract-end').value;
  }
  void action('answer_facts', body);
});
$('#answer-end').addEventListener('click', () => {
  const end = $('#end-date').value;
  if (!end) return;
  void action('answer_field', {contract_end: end});
});
$('#answer-period').addEventListener('click', () => {
  const value = Number($('#period-value').value);
  if (!Number.isInteger(value) || value < 1) return;
  void action('answer_field', {[$('#period-kind').value]: value});
});
$('#answer-custom-start').addEventListener('click', () => {
  const input = $('#custom-start-date');
  if (!input.value || !input.reportValidity()) return;
  void action('answer_field', {contract_start: input.value, independently_confirmed_start: true,
    payment_timing_confirmation: $('#payment-timing-confirmation').value});
});
$('#answer-requested').addEventListener('click', () => {
  const input = $('#requested-date');
  if (input.value && input.reportValidity()) void action('answer_field', {termination_requested_at: input.value});
});
$('#answer-paid').addEventListener('click', () => {
  const paid = Number($('#paid-amount').value);
  if (!Number.isInteger(paid) || paid < 1) return;
  const depositConfirmation = $('#paid-excludes-deposit');
  depositConfirmation.required = !$('#paid-excludes-deposit-field').hidden;
  if (!depositConfirmation.reportValidity()) return;
  void action('answer_field', {paid_amount: paid, confirm_paid_excludes_deposit: depositConfirmation.checked});
});
$('#find-clause-candidates').addEventListener('click', () => {
  const output = $('#clause-candidate-results');
  if (!$('#model-consent').checked) {
    output.textContent = '설정에서 구독 CLI에 마스킹한 증빙을 보내는 데 동의해 주세요.';
    return;
  }
  const path = casePath();
  const caseAtRequest = currentCase;
  void run(async () => {
    const {status, candidates} = await fetchData(path + '/clause-candidates', {});
    if (currentCase !== caseAtRequest || shownVersion) return;
    const notes = {
      unavailable: '연결된 구독 CLI가 없습니다. 계약서에서 반환 관련 문구를 직접 확인해 주세요.',
      scope_limit: '계약서가 없거나 처리 분량을 넘었습니다. 원본에서 직접 확인해 주세요.',
      model_error: '자동 후보 찾기를 완료하지 못했습니다. 계약서의 문구를 직접 확인해 주세요.',
      review_required: candidates.length
        ? '모델이 제출한 인용을 문서 텍스트와 대조했습니다. 문구의 실제 위치와 의미는 계약서 원본으로 확인해 주세요.'
        : '문서에서 대조할 수 있는 후보를 찾지 못했습니다. 반환 관련 문구가 있는지는 계약서 원본에서 확인해 주세요.',
    };
    const types = {refund: '반환', non_refundable: '환불 제한', penalty: '위약금', deduction: '공제',
      termination: '해지', transfer: '양도', suspension: '일시정지', extension: '기간 연장'};
    output.replaceChildren(el('p', notes[status]), ...candidates.map(({doc_id, page, quote, type, bbox, page_size}) => {
      const y = bbox && page_size?.[1] ? (bbox[1] + bbox[3]) / 2 / page_size[1] : null;
      const part = y == null ? '' : ` ${y < 1 / 3 ? '상단' : y < 2 / 3 ? '중앙' : '하단'}`;
      return el('p', `${types[type] ?? '반환 관련'} 후보 · ${doc_id} ${page}쪽${part} · ${quote}`);
    }));
    if (status === 'review_required' && candidates.length) {
      const confirm = el('button', '원본을 확인했는데 반환 조항이 있어요', 'btn btn-ghost');
      confirm.type = 'button';
      confirm.addEventListener('click', () => void action('answer_facts', {confirmed_refund_clause: true}));
      output.append(confirm);
    }
  });
});
$('#fact-refund-clause-present').addEventListener('click', () => void action('answer_facts', {confirmed_refund_clause: true}));
$('#refresh-cli').addEventListener('click', () => void run(async () =>
  renderCliStatus(await fetchData('/demo/cli-status?refresh=true'))));
$('#check-cli-models').addEventListener('click', () => void run(async () =>
  renderCliStatus(await fetchData('/demo/cli-status/check-models', {}))));
for (const selector of ['#retry', '#resume']) $(selector).addEventListener('click', () => void action('retry_extraction'));
$('#cli-results').addEventListener('submit', (event) => { event.preventDefault(); void importCli(); });
$('#primary-only').addEventListener('click', () => void importCli('primary'));
$('#review-only').addEventListener('click', () => void importCli('review'));
$('#history').addEventListener('change', (event) => {
  const select = event.currentTarget;
  const version = select.value;
  select.value = shownVersion;
  void run(async () => {
    const snapshot = version ? await fetchData(casePath() + '/versions/' + encodeURIComponent(version)) : currentCase.snapshot;
    shownVersion = select.value = version;
    renderSnapshot(snapshot, Boolean(version));
  });
});
$('#draft-options').addEventListener('submit', (event) => {
  event.preventDefault();
  void action('set_options', {
    consultation_guided: $('#guided').checked, want_certified_mail: $('#certified').checked,
    ...Object.fromEntries(SPECIAL_CONDITION_INPUTS.map(([id, field]) => [field, $(id).checked])),
  });
});
$('#arrival-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const arrived = $('#arrival-at').value;   // 예: 2026-06-12T10:30
  if (!arrived) return;
  void action('answer_field', {termination_arrived_at: arrived});
});
$('#followup-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const question = $('#question').value.trim();
  if (!question) return;
  void run(async () => renderAnswers(await fetchData(casePath() + '/follow-up', {question, version: shownSnapshot.version})));
});

const CHAT_KIND = {cancel_intent: '해지 의사', cancel_request_time: '해지 요청 시각', seller_offer: '사업자 환불 제안',
  seller_refusal: '사업자 환불 거절', deduction_mention: '공제 언급'};
const CHAT_STRENGTH = {clear: '명확', ambiguous: '애매'};
const CHAT_DEDUCTION = {penalty: '위약금', card_fee: '카드수수료', gift: '사은품'};
const CHAT_ENGINE = {rules: '규칙 기반', model: '구독 CLI 모델', rules_fallback: '규칙 기반(모델 실패로 대체)'};
let chatPreview = null;

function resetChat() {
  chatPreview = null;
  $('#chat-masked').hidden = true;
  $('#chat-result').replaceChildren();
}

function chatEntry(entry) {
  const c = entry.candidate;
  const tags = [CHAT_KIND[c.kind] ?? c.kind, CHAT_STRENGTH[c.strength], CHAT_DEDUCTION[c.deduction]].filter(Boolean);
  const box = el('div', undefined, 'chat-candidate');
  box.append(el('p', tags.join(' · ') + (c.needs_user_confirmation ? ' · 확인 필요' : ''), 'subhead'), el('blockquote', c.quote));
  const readable = c.kind === 'cancel_request_time' && c.requested_at;
  if (c.kind === 'cancel_request_time') {
    box.append(el('p', readable ? '읽은 시각: ' + c.requested_at.replace('T', ' ').slice(0, 16)
      : '날짜와 시각을 모두 읽지 못했어요. 해지 요청 시각은 직접 입력이 필요해요.', 'hint'));
  }
  if (entry.paired_intent) box.append(el('p', '이 시각을 쓰려면 같은 줄의 해지 의사 후보(' + entry.paired_intent + ')가 계약 전체를 끝내려는 말이 맞는지 먼저 확인해 주세요.', 'hint'));
  const apply = c.kind === 'cancel_request_time';
  if (!apply || readable) {
    const button = el('button', entry.confirmed ? '확인함' : apply ? '이 값 사용' : '확인했어요', 'btn btn-ghost');
    button.type = 'button';
    button.disabled = entry.confirmed;
    button.addEventListener('click', () => void run(async () => {
      const out = await fetchData(casePath() + '/chat/confirm', {candidate_id: entry.id});
      if (out.case) renderCase(out.case);
      renderChat(out.chat);
    }));
    box.append(button);
    if (!apply) box.append(el('p', '사건 계산에는 반영되지 않는 메모예요.', 'hint'));
  }
  return box;
}

function renderChat(view) {
  const nodes = [el('p', `${CHAT_ENGINE[view.engine] ?? view.engine} · 후보 ${view.entries.length}건 · 인용 검증 탈락 ${view.discarded}건`, 'hint'),
    el('p', view.notice, 'hint')];
  if (view.notes.length) nodes.push(textList(view.notes));
  if (!view.entries.length) nodes.push(el('p', '찾은 후보가 없어요. 규칙 기반은 구어체를 놓칠 수 있어요.'));
  nodes.push(...view.entries.map(chatEntry));
  $('#chat-result').replaceChildren(...nodes);
}

$('#chat-text').addEventListener('input', resetChat);
$('#chat-form').addEventListener('submit', (event) => {
  event.preventDefault();
  const text = $('#chat-text').value;
  void run(async () => {
    chatPreview = await fetchData(casePath() + '/chat/preview', {text});
    $('#chat-masked-text').textContent = chatPreview.masked_text.replaceAll('[마스킹]', '[개인정보 가림]');
    const found = Object.entries(chatPreview.masking_summary).map(([kind, count]) => `${kind} ${count}건`);
    $('#chat-masking-summary').textContent = found.length ? '가린 항목: ' + found.join(', ') : '가린 항목이 없어요. 직접 한 번 더 확인해 주세요.';
    $('#chat-model').hidden = !chatPreview.model_available || !$('#model-consent').checked;
    $('#chat-masked').hidden = false;
    $('#chat-result').replaceChildren();
  });
});
function findChatCandidates(useModel) {
  const text = $('#chat-text').value;
  if (!chatPreview) return;
  const body = {text, ...(useModel ? {approved_fingerprint: chatPreview.fingerprint} : {})};
  void run(async () => renderChat(await fetchData(casePath() + '/chat', body)));
}
$('#chat-rules').addEventListener('click', () => findChatCandidates(false));
$('#chat-model').addEventListener('click', () => findChatCandidates(true));

// AI 로그인 상태가 없으면 저장된 실제 실행 기록을 첫 번째 행동으로 안내한다(상태 확인은 모델을 부르지 않는다).
function showRecordFirst(noLogin) {
  $('#record-hint').hidden = !noLogin;
  if (!noLogin) return;
  const link = $('#record-link');
  link.className = 'btn btn-primary';
  link.parentElement.prepend(link);
  link.parentElement.querySelector('[href="#upload-form"]').className = 'btn btn-ghost';
}

async function initialize() {
  try {
    options = await fetchData('/demo/options');
    $('#ai-notice').textContent = options.notice;
    $('#followup-notice').textContent = options.followup_notice;
    $('#cli-notice').textContent = options.cli_notice;
    $('#draft-notice').textContent = options.draft_notice;
    $('#cli').replaceChildren(...Object.entries(options.cli_labels).map(([value, label]) => new Option(label, value)));
    $('#mode').querySelector('[value="cli_auto"]').disabled = true;
    try {
      const status = await fetchData('/demo/cli-status');
      renderCliStatus(status, true);
      showRecordFirst(!Object.values(status.providers).includes('connected'));
    } catch {
      showRecordFirst(true);
      $('#cli-status').textContent = '연결 상태를 확인하지 못했습니다. 연습용(AI 없음)과 수동 가져오기는 사용할 수 있습니다.';
    }
    renderMode();
    $('#start-case').disabled = false;

    const params = new URLSearchParams(location.search);
    if (params.has('case') && params.has('scenario')) {
      await run(async () => renderCase(await fetchData(casePath(params.get('scenario'), params.get('case')))));
    }
  } catch {
    error.textContent = '화면 설정을 불러오지 못했습니다. 서버를 확인한 뒤 새로고침해 주세요.';
  }
}
void initialize();
void setupHagwon();
copySellerMessage.addEventListener('click', async () => {
  const body = sellerMessageBody.value;
  if (!body) return;
  try {
    await navigator.clipboard.writeText(body);
    if (sellerMessageBody.value === body) sellerMessageStatus.textContent = '문구를 복사했습니다.';
  } catch {
    if (sellerMessageBody.value !== body) return;
    sellerMessageBody.focus();
    sellerMessageBody.select();
    sellerMessageStatus.textContent = '선택된 문구를 직접 복사해 주세요.';
  }
});

