// 「처리 과정 보기」. 서버가 남긴 실행 단계(이름, 도구, 상태, 근거 ID, 제공자, 시간)만 보여 준다. 모델의 생각은 만들지 않는다.
const STEP_STATUS = {found: '확인', insufficient: '부족', needs_user: '사용자 확인 필요', failed: '실패', refused: '거절',
  keyword: '낱말 규칙', accepted: '형식 검사 통과', invalid_response: '형식 검사에서 제외', timeout: '시간 초과',
  quota: '구독 한도', limit: '호출 상한', busy: '다른 호출 처리 중', model_unavailable: '모델 사용 불가',
  subscription_required: '로그인 필요'};

function el(tag, text, className) {
  const node = document.createElement(tag);
  if (text !== undefined) node.textContent = text;
  if (className) node.className = className;
  return node;
}

export function processView(steps) {
  const details = el('details', undefined, 'process');
  const list = el('ol', undefined, 'process-steps');
  for (const step of steps) {
    const item = el('li');
    const facts = [
      STEP_STATUS[step.status] ?? step.status,
      step.tool === 'law_search' && step.evidence_ids?.length ? `후보 ${step.evidence_ids.length}개` : '',
      step.evidence_ids?.length ? step.evidence_ids.join(', ') : '',
      [step.provider, step.model].filter(Boolean).join(' '),
      step.elapsed_ms >= 100 ? `${(step.elapsed_ms / 1000).toFixed(1)}초` : '',
      step.note ?? '',
    ].filter(Boolean).join(' · ');
    const tag = {model: '모델', code: '코드', user: '사용자'}[step.actor] ?? '코드';
    item.append(el('span', tag, `process-actor ${step.actor}`), el('strong', step.name));
    if (facts) item.append(el('span', facts, 'process-facts'));
    list.append(item);
  }
  details.append(el('summary', '처리 과정 보기'), list);
  return details;
}
