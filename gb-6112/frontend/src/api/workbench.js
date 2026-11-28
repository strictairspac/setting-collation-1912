import { request } from "./http.js";

export const api = {
  config: () => request("/workbench"),
  login: data => request("/auth/login", {method: "POST", data}),
  cases: () => request("/cases"),
  createCase: data => request("/cases", {method: "POST", data}),
  runs: () => request("/runs"),
  run: (id, signal) => request(`/runs/${id}`, {signal}),
  enqueue: (id, data) => request(`/cases/${id}/runs`, {method: "POST", data}),
  review: id => request(`/runs/${id}/review`),
  submitReview: (id, data) => request(`/runs/${id}/review`, {method: "POST", data}),
  export: id => request(`/runs/${id}/export`, {raw: true}),
  audit: () => request("/audit", {signal: AbortSignal.timeout(5000)}),
  handover: (id, signal) => request(`/handover/runs/${id}`, {signal}),
  handoverLookup: (query, signal) => request(`/handover/lookup?q=${encodeURIComponent(query)}`, {signal}),
  transfer: (id, data) => request(`/handover/runs/${id}/transfers`, {method: "POST", data}),
  receipts: id => request(`/handover/runs/${id}/receipts`),
  receipt: (id, key) => request(`/handover/runs/${id}/receipts/${encodeURIComponent(key)}`),
};
