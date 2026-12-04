"use client";

import { useState, type FormEvent } from "react";

export function WaitlistForm({ id }: { id?: string }) {
  const [email, setEmail] = useState("");
  const [state, setState] = useState<"idle" | "sending" | "done" | "error">("idle");

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setState("sending");
    try {
      const response = await fetch("/api/waitlist", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ email }),
      });
      setState(response.ok ? "done" : "error");
    } catch {
      setState("error");
    }
  }

  if (state === "done") {
    return (
      <p className="site-wait-done" role="status">
        You&apos;re on the list. We&apos;ll write when OHush is ready.
      </p>
    );
  }

  return (
    <form className="site-wait" id={id} onSubmit={onSubmit}>
      <label className="site-wait-label" htmlFor={id ? `${id}-email` : "waitlist-email"}>
        Email address
      </label>
      <input
        id={id ? `${id}-email` : "waitlist-email"}
        type="email"
        name="email"
        required
        autoComplete="email"
        placeholder="Email address"
        value={email}
        onChange={(event) => setEmail(event.target.value)}
      />
      <button type="submit" disabled={state === "sending"}>
        {state === "sending" ? "Joining…" : "Join the waitlist"}
      </button>
      {state === "error" ? <p className="site-wait-error">That email did not save. Try it again.</p> : null}
    </form>
  );
}
