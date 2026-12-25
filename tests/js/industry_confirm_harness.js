// app.js 의 업종 확인 구간(confirmKey~confirmIndustry)만 잘라 가짜 화면 요소로 실행해 시나리오를 검증한다. 브라우저·네트워크 없음.
const fs = require('fs');
const source = fs.readFileSync(process.argv[2], 'utf8');
const start = source.indexOf('// 업종 확인:');
const end = source.indexOf("$('#upload-form').addEventListener('submit'");
if (start < 0 || end < 0) throw new Error('업종 확인 구간을 찾지 못했습니다.');
const section = source.slice(start, end);

function makeEnv() {
  const log = {submits: 0, fetches: 0};
  const nodes = {};
  const node = (name, extra = {}) => (nodes[name] = Object.assign({hidden: true, textContent: '', onclick: null, listeners: {}, children: [],
    addEventListener(type, fn) { this.listeners[type] = fn; }, replaceChildren(...items) { this.children = items; }}, extra));
  node('#fact-industry', {value: ''});
  node('#industry-guess'); node('#industry-guess-text'); node('#industry-guess-list'); node('#industry-guess-keep');
  node('#upload-form', {requestSubmit() { log.submits += 1; }});
  const $ = (selector) => nodes[selector];
  const el = (tag, text) => ({tag, text, onclick: null, children: [], append(...c) { this.children.push(...c); }});
  const state = {pending: [], uploadId: 'u1', uploadDocs: [{doc_id: 'd1', kind: 'contract', pages: 1}], guessFail: false};
  const fetchData = () => {
    log.fetches += 1;
    return new Promise((resolve, reject) => state.pending.push({resolve, reject}));
  };
  const body = `${section}
    return {confirmIndustry, industryConfirmed, setUpload(id, docs) { uploadId = id; uploadDocs = docs; }, getKey: () => checkedKey};`;
  const factory = new Function('$', 'el', 'fetchData', 'renderIndustryNotice', 'hagwonConfigValue', `let uploadId = 'u1'; let uploadDocs = [{doc_id: 'd1', kind: 'contract', pages: 1}]; let hagwonConfig = hagwonConfigValue; ${body}`);
  const api = factory($, el, fetchData, () => {}, {scope_notice: ''});
  return {api, nodes, log, state, $};
}

const candidate = (industry) => ({industry, matched: [{quote: `${industry} 문구`}]});
const answer = (env, index, guess) => env.state.pending[index].resolve(guess);
const flush = () => new Promise((r) => setTimeout(r, 0));
const click = (env, i = 0) => env.nodes['#industry-guess-list'].children[i].children[0].onclick();
let failures = 0;
const check = (name, condition) => { if (!condition) { failures += 1; console.log(`FAIL ${name}`); } else console.log(`ok   ${name}`); };

(async () => {
  for (const industry of ['pilates', 'yoga', 'other_sports']) {
    const env = makeEnv();
    env.nodes['#fact-industry'].value = 'gym';
    const done = env.api.industryConfirmed();
    answer(env, 0, {candidates: [candidate('gym'), candidate(industry)], ambiguous: true});
    check(industry + ' 혼합 문서 제출 차단', !(await done) && env.log.submits === 0 &&
      env.nodes['#industry-guess-keep'].hidden && !env.nodes['#industry-guess'].hidden &&
      env.nodes['#industry-guess-list'].children.length === 0 && env.api.getKey() === null);
  }
  for (const [name, industry] of [['1 모르겠어요 → 학원 추천', 'academy'], ['2 모르겠어요 → 헬스장 추천', 'gym']]) {
    const env = makeEnv();
    const done = env.api.industryConfirmed();
    answer(env, 0, {candidates: [candidate(industry)], ambiguous: false});
    check(`${name}: 확인이 끝나기 전 제출 없음`, (await done) === false && env.log.submits === 0);
    click(env);
    check(`${name}: 업종 적용 + 제출 1회`, env.nodes['#fact-industry'].value === industry && env.log.submits === 1);
    check(`${name}: 확인 키가 바뀐 업종 기준`, env.api.getKey() !== null);
  }
  {
    const env = makeEnv(); env.nodes['#fact-industry'].value = 'gym';
    const done = env.api.industryConfirmed();
    answer(env, 0, {candidates: [candidate('academy')], conflict: {message: '다른 표현'}});
    await done;
    click(env);
    check('3 헬스장 → 학원 증빙 → 학원으로 변경(제출 1회)', env.nodes['#fact-industry'].value === 'academy' && env.log.submits === 1);
  }
  {
    const env = makeEnv(); env.nodes['#fact-industry'].value = 'gym';
    const done = env.api.industryConfirmed();
    answer(env, 0, {candidates: [candidate('academy')], conflict: {message: '다른 표현'}});
    await done;
    env.nodes['#industry-guess-keep'].onclick();
    check('4 업종 충돌 → 기존 선택 유지(제출 1회, 업종 그대로)', env.nodes['#fact-industry'].value === 'gym' && env.log.submits === 1);
  }
  {
    const env = makeEnv();
    const done = env.api.industryConfirmed();
    env.nodes['#fact-industry'].value = 'gym'; env.nodes['#fact-industry'].listeners.change();   // OCR 처리 중 업종 변경
    answer(env, 0, {candidates: [candidate('academy')], ambiguous: false});
    await flush();
    check('5 OCR 중 업종 변경: 이전 응답 폐기하고 다시 요청', env.log.fetches === 2 && env.log.submits === 0 && env.nodes['#industry-guess-list'].children.length === 0);
    answer(env, 1, {candidates: [], conflict: null});
    check('5 재확인 결과 반영(제출 안 함, 확인 완료)', (await done) === true && env.log.submits === 0);
  }
  {
    const env = makeEnv();
    const done = env.api.industryConfirmed();
    env.api.setUpload('u1', [{doc_id: 'd1', kind: 'contract', pages: 1}, {doc_id: 'd2', kind: 'receipt', pages: 1}]);   // OCR 중 증빙 추가
    answer(env, 0, {candidates: [candidate('academy')], ambiguous: false});
    await flush();
    check('6 OCR 중 증빙 추가: 이전 응답 폐기하고 다시 요청', env.log.fetches === 2 && env.nodes['#industry-guess-list'].children.length === 0);
    answer(env, 1, {candidates: [candidate('gym')], ambiguous: false});
    await done;
    check('6 새 응답으로 후보 표시', env.nodes['#industry-guess-list'].children.length === 1);
  }
  {
    const env = makeEnv();
    const done = env.api.industryConfirmed();
    answer(env, 0, {candidates: [candidate('academy')], ambiguous: false});
    await done;
    click(env); click(env); click(env);
    check('7 추천 버튼 중복 클릭: 제출 1회', env.log.submits === 1);
  }
  {
    const env = makeEnv();
    const done = env.api.industryConfirmed();
    env.state.pending[0].reject(new Error('ocr'));
    check('8 OCR 실패, 업종 미선택: 직접 고르라고 안내', (await done) === false && env.nodes['#industry-guess-text'].textContent.includes('직접 골라') && env.log.submits === 0);
    env.nodes['#fact-industry'].value = 'gym'; env.nodes['#fact-industry'].listeners.change();
    const again = env.api.industryConfirmed();
    env.state.pending[1].reject(new Error('ocr'));
    check('8 OCR 실패 후 직접 선택하면 그 업종으로 진행(캐시 안 함)', (await again) === true && env.api.getKey() === null);
  }
  {
    const env = makeEnv();
    const first = env.api.industryConfirmed();
    const second = env.api.industryConfirmed();
    check('중복 제출(추정 중): 두 번째는 무시', (await second) === false && env.log.fetches === 1);
    answer(env, 0, {candidates: [], conflict: null});
    await first;
  }
  process.exit(failures ? 1 : 0);
})();
