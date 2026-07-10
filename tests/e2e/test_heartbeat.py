"""Browser coverage for heartbeat failure recovery and lifecycle cleanup."""

from __future__ import annotations

import threading

from playwright.sync_api import Page, Route, expect

WARNING_TEXT = (
    "Connection lost. Reconnecting… Unsaved changes may not reach the server."
)


def test_visible_tab_recovers_immediately_after_two_heartbeat_failures(
    page: Page, fastapi_url: str
) -> None:
    heartbeat_statuses = [503, 503, 200]
    heartbeat_requests: list[int] = []
    request_arrived = [threading.Event() for _ in heartbeat_statuses]

    def route_heartbeat(route: Route) -> None:
        heartbeat_requests.append(len(heartbeat_requests) + 1)
        request_arrived[len(heartbeat_requests) - 1].set()
        status = heartbeat_statuses.pop(0)
        route.fulfill(status=status, content_type="application/json", body="{}")

    page.clock.install()
    page.route("**/api/heartbeat", route_heartbeat)
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)
    expect(page.get_by_test_id("connection-warning")).to_have_count(0)

    assert request_arrived[0].wait(timeout=5.0)
    page.clock.fast_forward(10_000)

    warning = page.get_by_test_id("connection-warning")
    expect(warning).to_be_visible()
    expect(warning).to_have_role("alert")
    expect(warning).to_have_attribute("aria-atomic", "true")
    expect(warning).to_have_text(WARNING_TEXT)
    assert len(heartbeat_requests) == 2

    page.evaluate(
        """
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          get: () => "visible",
        });
        document.dispatchEvent(new Event("visibilitychange"));
        """
    )

    expect(warning).to_have_count(0)
    assert request_arrived[2].is_set()
    assert len(heartbeat_requests) == 3


def test_hung_heartbeats_time_out_without_overlap_and_later_recover(
    page: Page, fastapi_url: str
) -> None:
    pending_routes: list[Route] = []

    page.add_init_script(
        """
        window.__heartbeatProbe = {
          started: 0,
          settled: 0,
          active: 0,
          maxActive: 0,
          aborted: 0,
        };
        const originalFetch = window.fetch.bind(window);
        window.fetch = (...args) => {
          const input = args[0];
          const url = input instanceof Request ? input.url : String(input);
          const isHeartbeat = new URL(url, window.location.href).pathname.endsWith(
            "/api/heartbeat",
          );
          let fetchPromise = originalFetch(...args);
          if (isHeartbeat) {
            window.__heartbeatProbe.started += 1;
            window.__heartbeatProbe.active += 1;
            window.__heartbeatProbe.maxActive = Math.max(
              window.__heartbeatProbe.maxActive,
              window.__heartbeatProbe.active,
            );
            const signal = args[1]?.signal;
            if (signal) {
              const abortPromise = new Promise((_, reject) => {
                signal.addEventListener(
                  "abort",
                  () => {
                    window.__heartbeatProbe.aborted += 1;
                    reject(new DOMException("heartbeat timed out", "AbortError"));
                  },
                  { once: true },
                );
              });
              fetchPromise = Promise.race([fetchPromise, abortPromise]);
            }
          }
          return fetchPromise.finally(() => {
            if (isHeartbeat) {
              window.__heartbeatProbe.settled += 1;
              window.__heartbeatProbe.active -= 1;
            }
          });
        };
        """
    )
    page.clock.install()
    page.route("**/api/heartbeat", lambda route: pending_routes.append(route))
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)
    assert page.evaluate("window.__heartbeatProbe") == {
        "started": 1,
        "settled": 0,
        "active": 1,
        "maxActive": 1,
        "aborted": 0,
    }

    page.clock.fast_forward(10_000)
    assert page.evaluate("window.__heartbeatProbe.aborted") == 1
    page.evaluate("async () => { await Promise.resolve(); await Promise.resolve(); }")
    assert page.evaluate("window.__heartbeatProbe") == {
        "started": 2,
        "settled": 1,
        "active": 1,
        "maxActive": 1,
        "aborted": 1,
    }
    pending_routes.pop(0).abort()
    page.clock.fast_forward(10_000)
    assert page.evaluate("window.__heartbeatProbe.aborted") == 2
    page.evaluate("async () => { await Promise.resolve(); await Promise.resolve(); }")
    pending_routes.pop(0).abort()

    warning = page.get_by_test_id("connection-warning")
    expect(warning).to_have_text(WARNING_TEXT)
    probe = page.evaluate("window.__heartbeatProbe")
    assert probe == {
        "started": 2,
        "settled": 2,
        "active": 0,
        "maxActive": 1,
        "aborted": 2,
    }

    page.evaluate(
        """
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          get: () => "visible",
        });
        document.dispatchEvent(new Event("visibilitychange"));
        """
    )
    assert page.evaluate("window.__heartbeatProbe.started") == 3
    assert page.evaluate("window.__heartbeatProbe.active") == 1
    pending_routes.pop().fulfill(status=200, content_type="application/json", body="{}")

    expect(warning).to_have_count(0)
    probe = page.evaluate("window.__heartbeatProbe")
    assert probe == {
        "started": 3,
        "settled": 3,
        "active": 0,
        "maxActive": 1,
        "aborted": 2,
    }


def test_interval_and_visibility_never_overlap_an_in_flight_heartbeat(
    page: Page, fastapi_url: str
) -> None:
    pending_routes: list[Route] = []
    active_requests = 0
    max_active_requests = 0

    def hold_heartbeat(route: Route) -> None:
        nonlocal active_requests, max_active_requests
        pending_routes.append(route)
        active_requests += 1
        max_active_requests = max(max_active_requests, active_requests)

    page.add_init_script(
        """
        window.__heartbeatStarted = 0;
        window.__heartbeatSettled = 0;
        const originalFetch = window.fetch.bind(window);
        window.fetch = (...args) => {
          const input = args[0];
          const url = input instanceof Request ? input.url : String(input);
          const isHeartbeat = new URL(url, window.location.href).pathname.endsWith(
            "/api/heartbeat",
          );
          if (isHeartbeat) window.__heartbeatStarted += 1;
          return originalFetch(...args).finally(() => {
            if (isHeartbeat) window.__heartbeatSettled += 1;
          });
        };
        """
    )
    page.clock.install()
    page.route("**/api/heartbeat", hold_heartbeat)
    page.goto(f"{fastapi_url}/")
    expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)
    assert len(pending_routes) == 1

    active_requests -= 1
    pending_routes.pop().fulfill(status=200, content_type="application/json", body="{}")
    page.wait_for_function("window.__heartbeatSettled === 1")
    page.clock.fast_forward(9_999)
    page.evaluate(
        """
        Object.defineProperty(document, "visibilityState", {
          configurable: true,
          get: () => "visible",
        });
        document.dispatchEvent(new Event("visibilitychange"));
        """
    )
    page.wait_for_function("window.__heartbeatStarted === 2")
    assert len(pending_routes) == 1

    page.clock.fast_forward(1)
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")

    assert len(pending_routes) == 1
    assert page.evaluate("window.__heartbeatStarted") == 2
    assert max_active_requests == 1

    active_requests -= 1
    pending_routes.pop().fulfill(status=200, content_type="application/json", body="{}")
    page.wait_for_function("window.__heartbeatSettled === 2")
    page.evaluate("document.dispatchEvent(new Event('visibilitychange'))")
    page.wait_for_function("window.__heartbeatStarted === 3")
    assert len(pending_routes) == 1
    assert max_active_requests == 1

    active_requests -= 1
    pending_routes.pop().fulfill(status=200, content_type="application/json", body="{}")
    page.wait_for_function("window.__heartbeatSettled === 3")


def test_terminal_state_removes_heartbeat_timer_and_visibility_listener(
    page: Page,
    fastapi_url: str,
) -> None:
    heartbeat_requests = 0
    pending_heartbeats: list[Route] = []

    def count_heartbeat(route: Route) -> None:
        nonlocal heartbeat_requests
        heartbeat_requests += 1
        pending_heartbeats.append(route)

    page.clock.install()
    page.route("**/api/heartbeat", count_heartbeat)
    page.route(
        "**/api/submit",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"ok": true}'
        ),
    )
    page.route(
        "**/api/cancel",
        lambda route: route.fulfill(
            status=200, content_type="application/json", body='{"ok": true}'
        ),
    )

    for action, terminal_text in (("Save", "Saved"), ("Cancel", "Cancelled")):
        page.goto(f"{fastapi_url}/")
        expect(page.get_by_label("name", exact=True)).to_be_visible(timeout=5000)
        requests_before_action = heartbeat_requests
        assert requests_before_action >= 1
        assert len(pending_heartbeats) == 1

        page.get_by_role("button", name=action, exact=True).click()
        expect(page.get_by_text(terminal_text, exact=True)).to_be_visible(timeout=5000)
        requests_at_terminal = heartbeat_requests
        pending_heartbeats.pop().fulfill(
            status=503, content_type="application/json", body="{}"
        )

        page.clock.fast_forward(30_000)
        page.evaluate(
            """
            Object.defineProperty(document, "visibilityState", {
              configurable: true,
              get: () => "visible",
            });
            document.dispatchEvent(new Event("visibilitychange"));
            """
        )
        expect(page.get_by_text(terminal_text, exact=True)).to_be_visible()

        assert heartbeat_requests == requests_at_terminal
        assert pending_heartbeats == []
