// 학원·교습소 화면. 서버가 준 값만 보여 주고 금액·날짜 계산은 하지 않는다(계산은 서버 코드).
// 모든 문자열은 textContent 로만 넣는다(HTML 삽입 없음). 마스킹 승인·모델 호출은 서버가 지문으로 막는다.
import {processView} from './process.js';

const $ = (selector) => document.querySelector(selector);

const KINDS = {contract: '수강신청서·계약서', receipt: '교습비 영수증·결제 내역', termination_notice: '환불 요청 기록',
  seller_reply: '학원 답변', message_capture: '문자·채팅 캡처', other: '출석부·시간표 등'};
const DECISIONS = {COMPLETE: ['금액까지 계산했어요', 'ok'], HOLD: ['지금은 계산을 보류해요', 'warn'], GUIDANCE: ['금액 없이 안내만 해요', 'warn']};
const FIELD_LABEL = {provider_type: '시설 구분', lesson_mode: '교습 방식', course_start: '교습 시작일', course_end: '교습 종료일',
  total_lesson_hours: '총 교습시간', paid_amount: '납부한 교습비', elapsed_lesson_hours: '경과 교습시간',
  termination_requested_at: '환불 요청 일시', period_within_one_month: '교습기간 1개월 이내', return_reason: '환불 사유',
  unable_from: '교습 불가 시작일'};
const CHOICE_LABEL = {academy: '학원', gyosupso: '교습소', learner_withdrawal: '본인 사정으로 수강 포기',
  provider_unable: '학원이 교습을 제공하지 못함', true: '예', false: '아니요'};
const CASE_KEY = 'refundkeeper.hagwon.case';

let current = null;
let busy = false;

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

const won = (value) => `${Number(value).toLocaleString('ko-KR')}원`;   // 표시용 서식(계산 아님)

async function call(path, body, method = body === undefined ? 'GET' : 'POST') {
  const headers = {'X-Model-Consent': $('#model-consent')?.checked ? '1' : '0'};
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const response = await fetch(path, {method, headers, body: body === undefined ? undefined : JSON.stringify(body), cache: 'no-store'});
  if (!response.ok) {
    const {detail} = await response.json().catch(() => ({}));
    const failure = new Error(typeof detail === 'string' ? detail : '요청을 처리하지 못했어요. 잠시 뒤 다시 시도해 주세요.');
    failure.status = response.status;
    throw failure;
  }
  return response.json();
}

async function guarded(task) {
  if (busy) return;
  busy = true;
  const flow = $('#hagwon-flow');
  const controls = [...flow.querySelectorAll('button:not(:disabled), input:not(:disabled), select:not(:disabled)')];
  controls.forEach((control) => { control.disabled = true; });
  $('#hagwon-error').textContent = '';
  $('#hagwon-progress').textContent = '확인하는 중이에요. 문서를 읽는 데 시간이 걸릴 수 있어요.';
  try {
    await task();
  } catch (failure) {
    $('#hagwon-error').textContent = failure.status ? failure.message : '서버에 연결하지 못했어요. 연결 상태를 확인한 뒤 다시 시도해 주세요.';
  } finally {
    $('#hagwon-progress').textContent = '';
    controls.forEach((control) => { control.disabled = false; });
    busy = false;
  }
}

function show(data) {
  current = data;
  sessionStorage.setItem(CASE_KEY, data.case_id);
  $('#hagwon-flow').hidden = false;
  renderReview(data);
  renderResult(data);
  $('#hagwon-title').focus();
  $('#hagwon-flow').scrollIntoView({behavior: 'smooth', block: 'start'});
}

// 가려지지 않은 개인정보를 사용자가 직접 골라 가린다(끌어서 영역 선택, 키보드는 화살표·Shift+화살표·Enter).
function maskPicker(data, doc, page) {
  const wrap = el('div', undefined, 'mask-picker');
  const image = el('img');
  image.src = `data:image/png;base64,${page.image_base64}`;
  image.alt = `${KINDS[doc.kind] || doc.kind} ${page.page}쪽, 개인정보를 가린 모습`;
  image.className = 'mask-image';
  image.draggable = false;
  const frame = el('div', undefined, 'mask-frame');
  const box = el('div', undefined, 'mask-selection');
  box.hidden = true;
  frame.append(image, box);
  const apply = el('button', '선택한 영역 가리기', 'btn btn-primary');
  apply.type = 'button';
  apply.hidden = true;
  const toggle = el('button', '직접 가릴 영역 고르기', 'btn btn-ghost');
  toggle.type = 'button';
  toggle.setAttribute('aria-pressed', 'false');
  const hint = el('p', '', 'hint');
  let picking = false;
  let rect = null;   // 화면 좌표(이미지 왼쪽 위 기준)
  const draw = () => {
    box.hidden = !rect;
    apply.hidden = !rect;
    if (!rect) return;
    Object.assign(box.style, {left: `${rect.x0}px`, top: `${rect.y0}px`, width: `${rect.x1 - rect.x0}px`, height: `${rect.y1 - rect.y0}px`});
  };
  const clamp = (r) => ({x0: Math.max(0, Math.min(r.x0, r.x1)), y0: Math.max(0, Math.min(r.y0, r.y1)),
    x1: Math.min(image.clientWidth, Math.max(r.x0, r.x1)), y1: Math.min(image.clientHeight, Math.max(r.y0, r.y1))});
  const local = (event) => { const b = image.getBoundingClientRect(); return [event.clientX - b.left, event.clientY - b.top]; };
  toggle.onclick = () => {
    picking = !picking;
    toggle.setAttribute('aria-pressed', String(picking));
    frame.classList.toggle('picking', picking);
    frame.tabIndex = picking ? 0 : -1;
    hint.textContent = picking ? '이미지 위를 끌어서 가릴 영역을 고르세요. 키보드는 이미지에 포커스를 두고 화살표(이동)·Shift+화살표(크기)·Enter(가리기)를 쓰세요.' : '';
    if (!picking) { rect = null; draw(); } else frame.focus();
  };
  let anchor = null;
  frame.addEventListener('pointerdown', (event) => {
    if (!picking) return;
    event.preventDefault();
    frame.setPointerCapture(event.pointerId);
    const [x, y] = local(event);
    anchor = [x, y];
    rect = clamp({x0: x, y0: y, x1: x, y1: y});
    draw();
  });
  frame.addEventListener('pointermove', (event) => {
    if (!anchor) return;
    const [x, y] = local(event);
    rect = clamp({x0: anchor[0], y0: anchor[1], x1: x, y1: y});
    draw();
  });
  const finish = () => { anchor = null; if (rect && (rect.x1 - rect.x0 < 6 || rect.y1 - rect.y0 < 6)) { rect = null; draw(); } };
  frame.addEventListener('pointerup', finish);
  frame.addEventListener('pointercancel', finish);
  frame.addEventListener('keydown', (event) => {
    if (!picking) return;
    const step = Math.max(4, Math.round(image.clientWidth * 0.02));
    const move = {ArrowLeft: [-1, 0], ArrowRight: [1, 0], ArrowUp: [0, -1], ArrowDown: [0, 1]}[event.key];
    if (event.key === 'Enter' && rect) { event.preventDefault(); apply.click(); return; }
    if (!move) return;
    event.preventDefault();
    if (!rect) {
      const w = image.clientWidth; const h = image.clientHeight;
      rect = {x0: w * 0.4, y0: h * 0.45, x1: w * 0.6, y1: h * 0.55};
    }
    if (event.shiftKey) rect = clamp({x0: rect.x0, y0: rect.y0, x1: rect.x1 + move[0] * step, y1: rect.y1 + move[1] * step});
    else {
      const dx = Math.max(-rect.x0, Math.min(image.clientWidth - rect.x1, move[0] * step));
      const dy = Math.max(-rect.y0, Math.min(image.clientHeight - rect.y1, move[1] * step));
      rect = {x0: rect.x0 + dx, y0: rect.y0 + dy, x1: rect.x1 + dx, y1: rect.y1 + dy};
    }
    draw();
  });
  apply.onclick = () => guarded(async () => {
    const scale = page.width / image.clientWidth;
    const bbox = [rect.x0 * scale, rect.y0 * scale, rect.x1 * scale, rect.y1 * scale].map((v) => Math.round(v * 10) / 10);
    show(await call(`/api/hagwon/cases/${data.case_id}/manual-mask`, {doc_id: doc.doc_id, page: page.page, bbox}));
  });
  wrap.append(frame, toggle, apply, hint);
  return wrap;
}

// ---------- 마스킹 확인(모델에 보내기 전 필수 단계)
function renderReview(data) {
  const box = $('#hagwon-review');
  box.hidden = data.status !== 'masking_review';
  if (box.hidden) return;
  const demo = data.scenario !== 'upload';
  const cards = data.masking.map((doc) => {
    const card = el('article', undefined, 'doc-card');
    const counts = Object.entries(doc.masking_summary).map(([kind, n]) => `${kind} ${n}건`).join(', ');
    card.append(el('h4', `${KINDS[doc.kind] || doc.kind} · ${doc.pages.length}쪽`),
      el('p', counts ? `가린 항목: ${counts}` : '가릴 개인정보를 찾지 못했어요. 직접 눈으로 확인해 주세요.', 'muted'));
    if (doc.unreadable_notice) card.append(el('p', doc.unreadable_notice, 'warn-text'));
    doc.pages.forEach((page) => card.append(maskPicker(data, doc, page)));
    return card;
  });
  $('#hagwon-review-docs').replaceChildren(...cards, ...(data.retention_notice ? [el('p', data.retention_notice, 'muted')] : []));
  $('#hagwon-review-lead').textContent = demo
    ? '가상 사건이라 실제 개인정보는 없어요. 승인하면 AI를 부르지 않는 연습용으로 읽어요.'
    : '가려지지 않은 이름·전화번호·계좌번호가 있으면 승인하지 마세요. 승인하기 전에는 내용이 어디로도 전송되지 않아요. 승인하면 가려진 이미지가 구독 CLI로 전송돼요.';
  $('#hagwon-approve').textContent = demo ? '가려진 모습을 확인했어요 · 연습용(AI 없음)으로 읽기' : '가려진 모습을 확인했어요 · 구독 CLI로 읽기';
  $('#hagwon-approve').onclick = () => guarded(async () => {
    const fingerprints = Object.fromEntries(data.masking.map((doc) => [doc.doc_id, doc.fingerprint]));
    if (!demo && !$('#model-consent')?.checked) throw Object.assign(new Error('화면 맨 아래 「구독 CLI 연결 상태」를 펼쳐 모델 사용 동의 체크박스를 먼저 켜 주세요.'), {status: 409});
    show(await call(`/api/hagwon/cases/${data.case_id}/approve`, {fingerprints, mode: demo ? 'demo' : 'cli_auto'}));
  });
}

// ---------- 결과
function section(title, ...children) {
  const wrapper = el('section', undefined, 'hg-block');
  wrapper.append(el('h3', title), ...children);
  return wrapper;
}

// 근거 한 줄과 '원문 쪽 보기'(개인정보를 가린 쪽 이미지를 같은 화면에서 펼친다).
function evidenceRow(data, e) {
  const row = el('div', undefined, 'hg-evidence');
  row.append(el('p', `${FIELD_LABEL[e.field] || e.field}: ${e.value}  ← ${KINDS[e.kind] || e.kind} ${e.page}쪽 "${e.quote}"`));
  const details = el('details');
  details.append(el('summary', `${KINDS[e.kind] || e.kind} ${e.page}쪽 이미지 보기(가려진 모습)`));
  details.addEventListener('toggle', () => {
    if (!details.open || details.querySelector('img')) return;
    const image = el('img');
    image.className = 'mask-image';
    image.alt = `${KINDS[e.kind] || e.kind} ${e.page}쪽, 근거가 된 문서(개인정보를 가린 모습)`;
    image.src = `/api/hagwon/cases/${data.case_id}/page/${encodeURIComponent(e.doc_id)}/${e.page}`;
    details.append(image);
  });
  row.append(details);
  return row;
}

function textBox(label, value, id) {
  const wrapper = el('div');
  const area = el('textarea');
  area.value = value;
  area.readOnly = true;
  area.rows = 10;
  area.id = id;
  const lab = el('label', label);
  lab.htmlFor = id;
  const copy = el('button', '복사하기', 'btn btn-ghost');
  copy.type = 'button';
  copy.onclick = async () => {
    try { await navigator.clipboard.writeText(value); copy.textContent = '복사했어요'; } catch { area.select(); copy.textContent = '선택됐어요 · 직접 복사해 주세요'; }
  };
  wrapper.append(lab, area, copy);
  return wrapper;
}

function questionInputs(report) {
  const form = el('form', undefined, 'hg-questions');
  const inputs = [];
  report.questions.forEach((q) => {
    const id = `hg-q-${q.field.replace(':', '-')}`;
    const label = el('label', q.question);
    label.htmlFor = id;
    let input;
    if (q.answer_type === 'text') input = el('input');
    else {
      input = el('select');
      const options = q.answer_type === 'yesno' ? ['true', 'false'] : q.choices;
      input.append(new Option('선택해 주세요', ''), ...options.map((value) => new Option((q.choice_labels && q.choice_labels[value]) || CHOICE_LABEL[value] || '선택지', value)));
    }
    input.id = id;
    input.dataset.field = q.field;
    if (q.answer_type === 'text') input.maxLength = 60;
    form.append(label, input, el('p', q.why, 'hint'));
    inputs.push(input);
  });
  const submit = el('button', '알려 주고 다시 계산하기', 'btn btn-primary');
  submit.type = 'submit';
  form.append(el('p', '직접 알려 주신 값은 증빙으로 확인된 값이 아니라 "사용자 진술"로 표시돼요.', 'hint'), submit);
  form.onsubmit = (event) => {
    event.preventDefault();
    const filled = inputs.filter((i) => i.value.trim());
    const resolutions = Object.fromEntries(filled.filter((i) => i.dataset.field.startsWith('resolve:')).map((i) => [i.dataset.field.slice(8), i.value]));
    const values = Object.fromEntries(filled.filter((i) => !i.dataset.field.startsWith('resolve:')).map((i) => [i.dataset.field, i.value.trim()]));
    if (!Object.keys(values).length && !Object.keys(resolutions).length) { $('#hagwon-error').textContent = '알려 줄 값을 하나 이상 입력하거나 맞는 쪽을 골라 주세요.'; return; }
    guarded(async () => show(await call(`/api/hagwon/cases/${current.case_id}/answer`, {values, resolutions})));
  };
  return form;
}

function sellerForm(data) {
  const form = el('form', undefined, 'hg-seller');
  const label = el('label', '학원이 안내한 환불 금액(원, 숫자만)');
  label.htmlFor = 'hg-seller-amount';
  const input = el('input');
  input.id = 'hg-seller-amount';
  input.inputMode = 'numeric';
  input.maxLength = 12;
  const submit = el('button', '비교하기', 'btn btn-ghost');
  submit.type = 'submit';
  form.append(label, input, submit);
  form.onsubmit = (event) => {
    event.preventDefault();
    if (!/^\d{1,10}$/.test(input.value.trim())) { $('#hagwon-error').textContent = '금액은 숫자만 입력해 주세요.'; return; }
    guarded(async () => show(await call(`/api/hagwon/cases/${data.case_id}/answer`, {values: {}, seller_amount: Number(input.value.trim())})));
  };
  return form;
}

function evidenceForm(data) {
  const form = el('form', undefined, 'hg-evidence');
  if (data.demo_supplement) {
    const add = el('button', '가상 출석부 추가하기(시연)', 'btn btn-primary');
    add.type = 'button';
    add.onclick = () => guarded(async () => show(await call(`/api/hagwon/cases/${data.case_id}/evidence`, {demo: true})));
    form.append(el('p', '이 가상 사건은 출석부가 없어서 보류됐어요. 출석부를 추가해 다시 계산해 볼 수 있어요.'), add);
    return form;
  }
  if (data.scenario !== 'upload') return form;
  const kind = el('select');
  kind.id = 'hg-extra-kind';
  Object.entries(KINDS).forEach(([value, label]) => kind.append(new Option(label, value)));
  const files = el('input');
  files.type = 'file';
  files.accept = 'image/png,image/jpeg';
  files.multiple = true;
  files.id = 'hg-extra-files';
  const kindLabel = el('label', '추가할 자료의 종류');
  kindLabel.htmlFor = 'hg-extra-kind';
  const filesLabel = el('label', '이미지 파일');
  filesLabel.htmlFor = 'hg-extra-files';
  const submit = el('button', '증빙 추가하고 가리기 확인하기', 'btn btn-ghost');
  submit.type = 'submit';
  form.append(kindLabel, kind, filesLabel, files, submit);
  form.onsubmit = (event) => {
    event.preventDefault();
    if (!files.files.length) { $('#hagwon-error').textContent = '추가할 이미지를 먼저 골라 주세요.'; return; }
    guarded(async () => {
      const uploadId = await uploadFiles(kind.value, [...files.files]);
      show(await call(`/api/hagwon/cases/${data.case_id}/evidence`, {upload_id: uploadId}));
    });
  };
  return form;
}

// 학원 사건의 법령 근거 질문. 금액과 저장 상태는 바뀌지 않는다.
function lawQuestion(data) {
  const form = el('form', undefined, 'hg-questions');
  const label = el('label', '환불 절차나 기준에 대해 물어보기');
  label.htmlFor = 'hg-law-question';
  const input = el('input');
  input.id = 'hg-law-question';
  input.maxLength = 500;
  input.required = true;
  const submit = el('button', '질문하기', 'btn btn-ghost');
  submit.type = 'submit';
  const output = el('div');
  output.setAttribute('aria-live', 'polite');
  form.append(label, input,
    el('p', '동의를 켜면 질문에서 고른 단어와 공개 법령 문장만 구독 CLI로 보내요. 켜지 않으면 관련 가능성이 있는 원문만 보여 줘요.', 'hint'),
    submit, output);
  form.onsubmit = (event) => {
    event.preventDefault();
    const question = input.value.trim();
    if (!question) return;
    guarded(async () => {
      const response = await call(`/api/hagwon/cases/${data.case_id}/follow-up`, {question});
      const blocks = response.message ? [el('p', response.message, 'hint')] : [];
      for (const answer of response.answers) {
        blocks.push(el('p', answer.detail, 'answer-detail'));
        if (answer.plain) {
          const plain = el('div', undefined, 'plain');
          plain.append(el('strong', 'AI가 쉽게 풀어 쓴 설명'), el('span', answer.plain));
          blocks.push(plain);
        }
        for (const source of answer.sources) {
          const item = el('details');
          item.append(el('summary', `${source.section} · ${source.version}`), el('blockquote', source.excerpt));
          blocks.push(item);
        }
      }
      if (response.steps.length) blocks.push(processView(response.steps));
      output.replaceChildren(...blocks);
    });
  };
  return form;
}

// 결과 화면의 처리 과정: 이 사건에 실제로 쓴 방식과 저장된 상태만 적는다.
function caseSteps(data) {
  const demo = data.scenario !== 'upload';
  return [
    {name: '개인정보 가리기 승인', actor: 'user'},
    {name: '증빙 읽기', actor: demo ? 'code' : 'model', note: demo ? '가상 응답(모델을 부르지 않음)' : data.engine},
    {name: '읽은 값 대조', actor: 'code', note: data.report.conflicts.length ? `서로 다른 값 ${data.report.conflicts.length}개` : '충돌 없음'},
    {name: '환급액 계산', actor: 'code', status: data.report.amount === null ? 'insufficient' : 'found'},
  ];
}

function renderResult(data) {
  const box = $('#hagwon-result');
  box.hidden = !data.report;
  if (!data.report) return;
  const report = data.report;
  const [label, tone] = DECISIONS[report.decision] || [report.decision, 'warn'];
  const blocks = [];
  const banner = el('div', undefined, `hg-banner ${tone}`);
  banner.append(el('strong', label));
  if (data.shown_version !== data.versions.at(-1).version) banner.append(el('span', ` · 예전 버전(${data.shown_version}번)을 보고 있어요`));
  blocks.push(banner);
  if (report.amount !== null) {
    const figure = el('p', undefined, 'hg-amount');
    figure.append(el('span', '돌려받을 수 있는 금액(계산값)', 'hg-amount-label'), el('strong', won(report.amount)));
    blocks.push(figure, el('p', report.result.formula, 'muted'));
    if (report.user_stated.length) blocks.push(el('p', `사용자가 직접 알려 준 값이 포함돼요: ${report.user_stated.map((f) => FIELD_LABEL[f] || f).join(', ')}`, 'warn-text'));
    if (report.comparison) {
      const c = report.comparison;
      const text = c.direction === 'same' ? '학원 안내 금액과 같아요.'
        : c.direction === 'seller_lower' ? `학원 안내 금액(${won(c.seller_amount)})이 ${won(Math.abs(Number(c.gap)))} 적어요. 산정 근거를 요청해 보세요.`
        : `학원 안내 금액(${won(c.seller_amount)})이 계산값보다 ${won(Math.abs(Number(c.gap)))} 많아요.`;
      blocks.push(el('p', text, `hg-compare ${c.direction}`));
    }
    blocks.push(sellerForm(data));
  } else {
    report.messages.forEach((message) => blocks.push(el('p', message)));
  }
  if (report.sources && report.sources.length) blocks.push(section('계산에 쓴 값과 출처', ...report.sources.map((r) => el('p', `${r.label}: ${r.value} — ${r.source}`))));
  if (report.reconcile_log && report.reconcile_log.length) blocks.push(section('증빙과 진술이 달랐던 항목의 처리 기록', ...report.reconcile_log.map((n) => el('p', n))));
  if (report.conflicts.length) blocks.push(section('서로 다른 값이 읽힌 항목', el('p', report.conflicts.map((f) => FIELD_LABEL[f] || f).join(', ') + ' — 아래에서 맞는 값을 알려 주세요.')));
  if (report.questions.length) blocks.push(section('확인이 필요해요', questionInputs(report)));
  if (report.checklist.length && report.decision !== 'COMPLETE') blocks.push(section('필요한 증빙', ...report.checklist.map((item) => el('p', `· ${item}`))));
  if (data.can_add_evidence) blocks.push(section('증빙 추가', evidenceForm(data)));
  if (report.evidence.length) {
    blocks.push(section('읽은 근거(증빙 원문 그대로)', ...report.evidence.map((e) => evidenceRow(data, e))));
  }
  if (report.rejected.length) blocks.push(section('확정하지 못한 값', ...report.rejected.map(([field, why]) => el('p', `${FIELD_LABEL[field] || field}: ${why}`))));
  if (report.draft) blocks.push(section('학원에 보낼 요청문(초안)', textBox('요청문', report.draft, 'hg-draft')));
  if (report.followups && report.followups.length) {
    blocks.push(section('이어서 궁금할 수 있는 질문(증빙·결과 기준)', ...report.followups.map((f) => {
      const item = el('details');
      item.append(el('summary', f.question), el('p', f.answer));
      return item;
    })));
  }
  blocks.push(section('1372 상담용 요약', textBox('상담 요약', report.counseling_summary, 'hg-summary')));
  if (data.retention_notice) blocks.push(section('저장과 삭제', el('p', data.retention_notice, 'muted')));
  const history = el('ol', undefined, 'hg-versions');
  data.versions.forEach((v) => {
    const item = el('li');
    const open = el('button', `${v.version}번 · ${v.trigger} · ${v.decision === 'COMPLETE' ? `계산 ${won(v.amount)}` : '보류·안내'}`, 'btn btn-ghost');
    open.type = 'button';
    open.onclick = () => guarded(async () => show(await call(`/api/hagwon/cases/${data.case_id}?version=${v.version}`)));
    item.append(open);
    history.append(item);
  });
  blocks.push(section('결과 이력', history));
  blocks.push(section('법령 근거 질문', lawQuestion(data)));
  blocks.push(processView(caseSteps(data)));
  blocks.push(el('p', `읽은 방법: ${data.engine}`, 'muted'));
  blocks.push(...data.notices.map((notice) => el('p', notice, 'hint')));
  const remove = el('button', '이 사건 지우기', 'btn btn-ghost');
  remove.type = 'button';
  remove.onclick = () => {
    if (!remove.dataset.armed) { remove.dataset.armed = '1'; remove.textContent = '정말 지울까요? 한 번 더 누르면 지워져요'; return; }
    guarded(async () => {
      await call(`/api/hagwon/cases/${data.case_id}`, undefined, 'DELETE');
      sessionStorage.removeItem(CASE_KEY);
      current = null;
      $('#hagwon-flow').hidden = true;
    });
  };
  blocks.push(remove);
  box.replaceChildren(...blocks);
}

// ---------- 시작
async function uploadFiles(kind, files) {
  const {upload_id: uploadId} = await call('/demo/uploads', {});
  let docId = null;
  for (const file of files) {
    const query = new URLSearchParams({kind, ...(docId ? {doc_id: docId} : {})});
    const response = await fetch(`/demo/uploads/${uploadId}/pages?${query}`, {method: 'POST', headers: {'Content-Type': 'application/octet-stream'}, body: file});
    if (!response.ok) {
      await fetch(`/demo/uploads/${uploadId}`, {method: 'DELETE'}).catch(() => {});
      const {detail} = await response.json().catch(() => ({}));
      throw Object.assign(new Error(typeof detail === 'string' ? detail : '파일을 올리지 못했어요.'), {status: response.status});
    }
    docId = (await response.json()).doc_id;
  }
  return uploadId;
}

export function readStatements() {
  const month = $('#hg-month').value;
  return {
    ...($('#hg-provider').value ? {provider_type: $('#hg-provider').value} : {}),
    ...($('#hg-reason').value ? {return_reason: $('#hg-reason').value} : {}),
    ...(month ? {period_within_one_month: month === 'true'} : {}),
  };
}

// 업로드된 자료(/demo/uploads)로 사건을 시작한다. 성공하면 true.
export async function startUpload(uploadId) {
  let started = false;
  await guarded(async () => {
    show(await call('/api/hagwon/cases', {upload_id: uploadId, user: readStatements()}));
    started = true;
  });
  return started;
}

export async function setupHagwonFlow() {
  const saved = sessionStorage.getItem(CASE_KEY);   // 새로고침해도 진행 중인 사건으로 돌아간다(없어졌으면 기록을 지운다)
  if (saved) {
    call(`/api/hagwon/cases/${encodeURIComponent(saved)}`).then(show, () => sessionStorage.removeItem(CASE_KEY));
  }
  try {
    const scenarios = await call('/api/hagwon/cases/demo-scenarios');
    const list = $('#hagwon-demo-list');
    list.replaceChildren(...scenarios.map((s) => {
      const button = el('button', `${s.title} 체험하기`, 'btn btn-ghost');
      button.type = 'button';
      button.title = s.summary;
      button.onclick = () => guarded(async () => show(await call('/api/hagwon/cases/demo', {scenario: s.key})));
      const item = el('li');
      item.append(button, el('span', ` ${s.summary}`, 'muted'));
      return item;
    }));
  } catch { /* 학원 기능 없음 */ }
}
