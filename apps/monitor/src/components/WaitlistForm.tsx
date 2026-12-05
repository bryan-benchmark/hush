"use client";

import { useState, type FormEvent } from "react";

type Phase = "idle" | "sending" | "done" | "duplicate" | "error";

const QUESTIONS: { name: "watch" | "setup" | "during" | "rather" | "prototype"; label: string; options: string[] }[] = [
  {
    name: "watch",
    label: "What do you primarily watch?",
    options: ["Live sports", "Movies and shows", "News", "A bit of everything"],
  },
  {
    name: "setup",
    label: "What does the television play through?",
    options: ["The TV speakers", "A soundbar", "A receiver and speakers", "Headphones", "Not sure"],
  },
  {
    name: "during",
    label: "What do you do during commercials now?",
    options: ["Mute them", "Leave the room", "Talk over them", "Just endure them"],
  },
  {
    name: "rather",
    label: "What would you rather hear?",
    options: ["Silence", "Rain or ambience", "Music", "Not sure"],
  },
  {
    name: "prototype",
    label: "Would you try a prototype?",
    options: ["Yes", "Not now"],
  },
];

export function WaitlistForm({ id }: { id?: string }) {
  const fieldId = id ? `${id}-email` : "waitlist-email";
  const [email, setEmail] = useState("");
  const [phase, setPhase] = useState<Phase>("idle");
  const [researchPhase, setResearchPhase] = useState<"open" | "sending" | "saved" | "closed" | "error">("open");

  async function onSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    setPhase("sending");
    try {
      const response = await fetch("/api/waitlist", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ email }),
      });
      if (!response.ok) {
        setPhase("error");
        return;
      }
      const body = (await response.json()) as { duplicate?: boolean };
      setPhase(body.duplicate ? "duplicate" : "done");
    } catch {
      setPhase("error");
    }
  }

  async function onResearch(event: FormEvent<HTMLFormElement>) {
    event.preventDefault();
    const data = new FormData(event.currentTarget);
    const research: Record<string, string> = {};
    for (const question of QUESTIONS) {
      const value = data.get(question.name);
      if (typeof value === "string" && value) research[question.name] = value;
    }
    if (!Object.keys(research).length) {
      setResearchPhase("closed");
      return;
    }
    setResearchPhase("sending");
    try {
      const response = await fetch("/api/waitlist", {
        method: "POST",
        headers: { "content-type": "application/json" },
        body: JSON.stringify({ email, research }),
      });
      setResearchPhase(response.ok ? "saved" : "error");
    } catch {
      setResearchPhase("error");
    }
  }

  if (phase === "done" || phase === "duplicate") {
    return (
      <div className="site-wait-success">
        <p className="site-wait-done" role="status">
          {phase === "duplicate"
            ? "You're already on the list. We'll write when there's something real to bring home."
            : "You're in. We'll write when there's something real to bring home."}
        </p>
        {researchPhase === "saved" ? (
          <p className="site-fine">Thanks. That helps.</p>
        ) : null}
        {researchPhase === "open" || researchPhase === "sending" || researchPhase === "error" ? (
          <form className="site-research" onSubmit={onResearch}>
            <p>A few optional questions. Skip anything.</p>
            {QUESTIONS.map((question) => (
              <label key={question.name}>
                <span>{question.label}</span>
                <select name={question.name} defaultValue="">
                  <option value="">Skip</option>
                  {question.options.map((option) => (
                    <option key={option} value={option}>
                      {option}
                    </option>
                  ))}
                </select>
              </label>
            ))}
            <div className="site-research-actions">
              <button type="submit" disabled={researchPhase === "sending"}>
                {researchPhase === "sending" ? "Sending…" : "Send answers"}
              </button>
              <button type="button" className="site-text-button" onClick={() => setResearchPhase("closed")}>
                No thanks
              </button>
            </div>
            {researchPhase === "error" ? (
              <p className="site-wait-error">Your email is saved. Those answers did not send.</p>
            ) : null}
          </form>
        ) : null}
      </div>
    );
  }

  return (
    <form className="site-wait" id={id} onSubmit={onSubmit}>
      <label className="site-wait-label" htmlFor={fieldId}>
        Email address
      </label>
      <input
        id={fieldId}
        type="email"
        name="email"
        required
        autoComplete="email"
        inputMode="email"
        placeholder="Email address"
        value={email}
        aria-invalid={phase === "error"}
        onChange={(event) => setEmail(event.target.value)}
      />
      <button type="submit" disabled={phase === "sending"}>
        {phase === "sending" ? "One moment…" : "Get early access"}
      </button>
      {phase === "error" ? (
        <p className="site-wait-error" role="alert">
          That email did not save. Try it again.
        </p>
      ) : null}
    </form>
  );
}
