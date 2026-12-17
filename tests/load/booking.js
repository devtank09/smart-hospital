// k6 booking load test (docs/09 §4): 200 concurrent booking users for 10 min vs the booking SLO.
//
// Flow per iteration: (pre-issued token | login) -> search free slots -> book (unique slot per VU)
// -> receptionist check-in. A small "contention" scenario books the same slot from many VUs to
// exercise the ADR-019 partial unique index (409 DB_CONFLICT is an expected outcome there).
//
// Env:
//   GATEWAY      base URL of the gateway (default http://localhost:8080)
//   TOKENS       path to a JSON file: {"patients":[{"token":"..","patient_id":".."}], "receptionist":".."}
//                (synthetic users only). If absent, USERNAME_PREFIX/PASSWORD + POST /v1/auth/login is used.
//   DEPARTMENT   department code to search (default GEN)
//   DATE         slot date YYYY-MM-DD (default: tomorrow)
//
// Run: k6 run -e GATEWAY=https://<apim>/ -e TOKENS=./tokens.json tests/load/booking.js
import http from 'k6/http';
import { check, sleep } from 'k6';
import exec from 'k6/execution';

const GATEWAY = (__ENV.GATEWAY || 'http://localhost:8080').replace(/\/$/, '');
const DEPARTMENT = __ENV.DEPARTMENT || 'GEN';
const DATE = __ENV.DATE || new Date(Date.now() + 86400000).toISOString().slice(0, 10);
const TOKENS = __ENV.TOKENS ? JSON.parse(open(__ENV.TOKENS)) : null;

// 409 is a legitimate business answer (slot taken) and must not count as an HTTP failure.
http.setResponseCallback(http.expectedStatuses({ min: 200, max: 299 }, 409));

export const options = {
  scenarios: {
    booking: {
      executor: 'ramping-vus',
      startVUs: 0,
      stages: [
        { duration: '1m', target: 200 },
        { duration: '10m', target: 200 },
        { duration: '30s', target: 0 },
      ],
      exec: 'booking',
      gracefulRampDown: '30s',
    },
    contention: {
      executor: 'constant-vus',
      vus: 20,
      duration: '2m',
      startTime: '2m',
      exec: 'contention',
    },
  },
  thresholds: {
    'http_req_duration{name:book}': ['p(95)<800'],
    'http_req_duration{name:search}': ['p(95)<800'],
    http_req_failed: ['rate<0.01'],
    checks: ['rate>0.99'],
  },
};

function login(i) {
  if (TOKENS) {
    const p = TOKENS.patients[i % TOKENS.patients.length];
    return { token: p.token, patientId: p.patient_id, receptionist: TOKENS.receptionist };
  }
  const prefix = __ENV.USERNAME_PREFIX || 'loadpatient';
  const res = http.post(`${GATEWAY}/v1/auth/login`,
    JSON.stringify({ username: `${prefix}${i % 1000}`, password: __ENV.PASSWORD }),
    { headers: { 'Content-Type': 'application/json' }, tags: { name: 'login' } });
  const rec = http.post(`${GATEWAY}/v1/auth/login`,
    JSON.stringify({ username: __ENV.RECEPTIONIST_USER || 'loadreception', password: __ENV.PASSWORD }),
    { headers: { 'Content-Type': 'application/json' }, tags: { name: 'login' } });
  const me = http.get(`${GATEWAY}/v1/auth/me`,
    { headers: { Authorization: `Bearer ${res.json('access_token')}` }, tags: { name: 'me' } });
  return { token: res.json('access_token'), patientId: me.json('patient_id'), receptionist: rec.json('access_token') };
}

const sessions = {};
function session() {
  const vu = exec.vu.idInTest;
  if (!sessions[vu]) sessions[vu] = login(vu);
  return sessions[vu];
}

function hdr(token, extra) {
  return Object.assign({ Authorization: `Bearer ${token}`, 'Content-Type': 'application/json' }, extra || {});
}

function search(s) {
  const res = http.get(`${GATEWAY}/v1/appointments/slots?department=${DEPARTMENT}&date=${DATE}`,
    { headers: hdr(s.token), tags: { name: 'search' } });
  check(res, { 'search 200': (r) => r.status === 200 });
  return res.status === 200 ? res.json('items') || [] : [];
}

function book(s, slot) {
  return http.post(`${GATEWAY}/v1/appointments`,
    JSON.stringify({ patient_id: s.patientId, doctor_id: slot.doctor_id, slot_start: slot.start, channel: 'portal' }),
    { headers: hdr(s.token, { 'Idempotency-Key': `k6-${exec.vu.idInTest}-${exec.scenario.iterationInTest}` }),
      tags: { name: 'book' } });
}

export function booking() {
  const s = session();
  const slots = search(s);
  if (slots.length === 0) { sleep(1); return; }
  // unique slot per VU where possible: spread VUs across the free list
  const slot = slots[(exec.vu.idInTest * 7 + exec.scenario.iterationInTest) % slots.length];
  const res = book(s, slot);
  check(res, { 'book 201/409': (r) => r.status === 201 || r.status === 409 });
  if (res.status === 201 && s.receptionist) {
    const ci = http.post(`${GATEWAY}/v1/appointments/${res.json('id')}/checkin`, null,
      { headers: hdr(s.receptionist), tags: { name: 'checkin' } });
    check(ci, { 'checkin 200': (r) => r.status === 200 });
  }
  sleep(1);
}

export function contention() {
  const s = session();
  const slots = search(s);
  if (slots.length === 0) { sleep(1); return; }
  const res = book(s, slots[0]); // everyone races for the first free slot
  check(res, { 'contention 201/409': (r) => r.status === 201 || r.status === 409 });
  if (res.status === 409) {
    check(res, { 'conflict code DB_CONFLICT': (r) => r.json('error.code') === 'DB_CONFLICT' });
  }
  sleep(0.5);
}
