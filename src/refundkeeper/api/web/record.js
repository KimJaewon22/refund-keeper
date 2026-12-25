// 저장된 실행 기록(record.json)을 읽어 보여 주기만 한다. 서버의 모델 경로를 부르지 않는다.
const FIELDS = {contract_start: '계약 시작일', contract_end: '계약 종료일', contract_days: '총 이용일수', list_price: '정상가',
  discounted_price: '할인가', paid_amount: '실제 결제액', termination_requested_at: '해지 요청 일시',
  termination_arrived_at: '해지 도달 일시', first_visit: '첫 방문일', vendor_refund_amount: '사업자 안내액',
  vendor_formula_text: '사업자 산식', contract_refund_text: '계약 환불 문구', payment_date: '결제일',
  contract_sessions: '총 횟수', used_sessions: '이용 횟수', termination_proof: '해지 통보 증빙'};
const DOCS = {contract: '계약서', notice: '해지 통지', visit_log: '이용 내역', seller_reply: '사업자 답변', receipt: '영수증'};
const STAGES = {extraction: '증빙 읽기', routing: '질문 나누기', judge: '근거 충분성 판정', plain: '쉬운 설명 작성',
  explanation: '담당 설명 구성', synthesis: '답변 순서 정리', other: '기타'};

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

function section(title, ...children) {
  const box = el('section', undefined, 'sheet');
  box.append(el('h2', title), ...children);
  return box;
}

function list(items) {
  const ul = el('ul');
  ul.append(...items.map((item) => (item instanceof Node ? item : el('li', item))));
  return ul;
}

function folded(title, ...children) {
  const details = el('details');
  details.append(el('summary', title), ...children);
  return details;
}

const won = (value) => `${Number(value).toLocaleString('ko-KR')}원`;
const shown = (field, value) => (['list_price', 'discounted_price', 'paid_amount', 'vendor_refund_amount'].includes(field)
  ? won(value) : String(value).replace('T', ' ').slice(0, 40));
const callLine = (call) => `${STAGES[call.stage] ?? call.stage} · ${call.provider} ${call.model} · ${call.seconds}초 · `
  + `${call.outcome === 'replied' ? '응답 받음' : `실패(${call.outcome})`}`;

function callDetails(call) {
  const hashes = [`보낸 지시문 SHA-256 ${call.prompt_sha256}`,
    ...call.image_sha256.map((hash, i) => `보낸 가린 이미지 ${i + 1} SHA-256 ${hash}`)];
  const raw = el('pre', call.response ? JSON.stringify(call.response, null, 1) : '응답 없음', 'record-raw');
  return folded(`${call.n}. ${callLine(call)}`, raw, list(hashes));
}

function fieldRows(evidenceCase) {
  return Object.entries(evidenceCase ?? {}).filter(([name, fact]) => FIELDS[name] && fact?.value !== undefined && fact.value !== null)
    .map(([name, fact]) => {
      const item = el('li', `${FIELDS[name]} · ${shown(name, fact.value)}`);
      item.append(...(fact.evidence ?? []).map((e) => el('blockquote', `${DOCS[e.doc_id] ?? e.doc_id} ${e.page}쪽 「${e.quote}」`)));
      return item;
    });
}

function render(record) {
  const day = record.recorded_at.slice(0, 10);
  document.querySelector('#banner').replaceChildren(
    el('strong', `${day}에 실제 AI로 실행한 기록입니다. 지금 AI를 호출하지 않습니다.`),
    el('br'), document.createTextNode(record.synthetic));
  const root = document.querySelector('#record');
  const extraction = record.calls.filter((c) => c.stage === 'extraction');
  const last = record.rounds.at(-1);

  root.append(section('1. AI가 읽은 값',
    el('p', '개인정보를 가린 이미지를 두 모델이 각각 읽었습니다. 아래를 펼치면 AI가 돌려준 JSON 원문이 있습니다.', 'muted'),
    ...extraction.map(callDetails)));

  const rejected = record.rounds.flatMap((round) => round.rejected);
  const conflicts = record.rounds.flatMap((round) => round.value_conflicts ?? []);
  root.append(section('2. 코드가 원문과 대조한 결과',
    el('p', `교차 검토: ${last.reviewed_by || '없음'}. 읽은 값마다 인용문이 문서에 실제로 있는지 코드가 확인했습니다.`, 'muted'),
    el('h3', '확정한 값'), list(fieldRows(last.case)),
    el('h3', '버린 값'), rejected.length ? list(rejected.map(([name, reason]) => `${FIELDS[name] ?? name}: ${reason}`))
      : el('p', '이번 실행에서는 버린 값이 없습니다.'),
    el('h3', '두 모델이 다르게 읽은 값'), conflicts.length ? el('pre', JSON.stringify(conflicts, null, 1), 'record-raw')
      : el('p', '없습니다.'),
    el('h3', '영수증을 더하기 전'),
    list((record.before_receipt ?? []).map((issue) => `확정하지 않음: ${issue.message}`))));

  const result = record.result?.result;
  const variants = record.result?.variant_amounts ?? {};
  const seller = last.case?.vendor_refund_amount?.value;
  const lines = result ? [`검산액 ${won(result.amount_rounded)}`, ...(seller ? [`사업자 안내액 ${won(seller)}`,
    `차이 ${won(Number(result.amount_rounded) - Number(seller))}`] : []), `산식 ${result.formula}`,
    ...Object.entries(variants.date_basis ?? {}).map(([key, amount]) =>
      `${key === 'arrived_at' ? '사업자가 받은 날' : '해지를 요청한 날'} 기준 ${amount}`)] : ['금액을 내지 않았습니다.'];
  root.append(section('3. 계산', el('p', '금액은 AI가 아니라 코드가 계산합니다.', 'muted'), list(lines),
    el('h3', '확인할 것'), list(result?.notes ?? [])));

  root.append(section('4. 답변', ...record.followups.map((followup) => {
    const reply = followup.response;
    const calls = record.calls.filter((c) => followup.call_numbers.includes(c.n));
    const body = [el('p', `${followup.seconds}초 · 모델 호출 ${calls.length}회`, 'muted')];
    if (reply.summary) body.push(el('p', reply.summary));
    if (reply.message) body.push(el('p', reply.message));
    for (const answer of reply.answers ?? []) {
      const detail = el('p', answer.detail, 'record-answer');
      body.push(detail);
      if (answer.plain) body.push(el('p', `AI가 쉽게 풀어 쓴 설명: ${answer.plain}`, 'record-answer'));
    }
    if (!(reply.answers ?? []).length) body.push(el('p', '법령 근거를 답으로 내지 않았습니다.', 'muted'));
    body.push(folded('처리 과정', list((reply.steps ?? []).map((step) => `${step.name} · ${step.status}`
      + `${step.seconds ? ` · ${step.seconds}초` : ''}`))), ...calls.map(callDetails));
    const box = el('article');
    box.append(el('h3', `질문: ${followup.question}`), ...body);
    return box;
  })));
}

try {
  const response = await fetch('./record.json', {cache: 'no-store'});
  if (!response.ok) throw new Error(String(response.status));
  render(await response.json());
} catch (error) {
  console.error(error);
  document.querySelector('#banner').replaceChildren(el('strong', '저장된 기록을 열지 못했습니다.'));
}
