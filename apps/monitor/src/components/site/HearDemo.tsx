"use client";

import { useEffect, useRef, useState } from "react";

type Step = "show" | "commercial" | "hush" | "back";
type Bed = "silence" | "rain" | "song";

const STEPS: { id: Step; label: string; caption: string; ms: number }[] = [
  { id: "show", label: "Your show", caption: "Your show is playing.", ms: 2600 },
  { id: "commercial", label: "Commercial", caption: "A commercial starts.", ms: 2200 },
  { id: "hush", label: "Your break", caption: "The commercial takes a break.", ms: 3400 },
  { id: "back", label: "Your show", caption: "Your show comes back.", ms: 2400 },
];

const BARS = 48;

export function HearDemo() {
  const [step, setStep] = useState<Step | null>(null);
  const [bed, setBed] = useState<Bed>("silence");
  const [running, setRunning] = useState(false);
  const [heights, setHeights] = useState<number[]>(() => calmBars());
  const bedRef = useRef(bed);
  const stepRef = useRef(step);
  const stopRef = useRef<() => void>(() => {});
  const engineRef = useRef<ReturnType<typeof createIllustration> | null>(null);
  bedRef.current = bed;
  stepRef.current = step;

  useEffect(() => () => stopRef.current(), []);

  function finish() {
    stopRef.current();
    stopRef.current = () => {};
    engineRef.current = null;
    setRunning(false);
    setStep(null);
    setHeights(calmBars());
  }

  function play() {
    finish();
    const reduced = window.matchMedia("(prefers-reduced-motion: reduce)").matches;
    const engine = createIllustration(bedRef);
    engineRef.current = engine;
    const timers: number[] = [];
    let elapsed = 0;
    const started = performance.now();
    setRunning(true);

    let frame = 0;
    let lastPaint = 0;
    const draw = () => {
      frame = window.requestAnimationFrame(draw);
      const now = performance.now();
      if (now - lastPaint < 90) return;
      lastPaint = now;
      setHeights(shapeBars(stepAt(now - started), now, bedRef.current));
    };
    if (!reduced) frame = window.requestAnimationFrame(draw);

    for (const item of STEPS) {
      const at = elapsed;
      timers.push(
        window.setTimeout(() => {
          setStep(item.id);
          engine.play(item.id);
          if (reduced) setHeights(shapeBars(item.id, 0, bedRef.current));
        }, at),
      );
      elapsed += item.ms;
    }
    timers.push(window.setTimeout(finish, elapsed));

    stopRef.current = () => {
      timers.forEach((timer) => window.clearTimeout(timer));
      window.cancelAnimationFrame(frame);
      engine.stop();
    };
  }

  function chooseBed(next: Bed) {
    bedRef.current = next;
    setBed(next);
    if (stepRef.current === "hush") engineRef.current?.play("hush");
  }

  const caption = STEPS.find((item) => item.id === step)?.caption ?? "Press play. Nothing starts until you do.";

  return (
    <div className="site-demo">
      <p className="site-demo-note">An illustration with made-up sound. Not a recording of OHush on a television.</p>
      <ol className="site-demo-steps">
        {STEPS.map((item) => (
          <li key={item.id} aria-current={step === item.id ? "step" : undefined}>
            {item.label}
          </li>
        ))}
      </ol>
      <div className={`site-stage-sound${step === "hush" ? " is-hush" : ""}${step === "commercial" ? " is-ad" : ""}`}>
        <div className="site-wave" aria-hidden="true">
          {heights.map((height, index) => (
            <i key={index} style={{ height: `${height}%` }} />
          ))}
        </div>
        <p className="site-demo-caption" aria-live="polite">
          {caption}
        </p>
      </div>
      <div className="site-demo-controls">
        <button type="button" className="site-button" onClick={running ? finish : play}>
          {running ? "Stop" : "Play the difference"}
        </button>
        <fieldset>
          <legend>What would you rather hear?</legend>
          {(
            [
              ["silence", "Silence"],
              ["rain", "Rain"],
              ["song", "A quieter song"],
            ] as const
          ).map(([value, label]) => (
            <label key={value}>
              <input
                type="radio"
                name="rather-hear"
                value={value}
                checked={bed === value}
                onChange={() => chooseBed(value)}
              />
              {label}
            </label>
          ))}
        </fieldset>
      </div>
    </div>
  );
}

function stepAt(elapsed: number): Step {
  let cursor = 0;
  for (const item of STEPS) {
    cursor += item.ms;
    if (elapsed < cursor) return item.id;
  }
  return "back";
}

function calmBars() {
  return Array.from({ length: BARS }, (_, index) => Math.round(18 + Math.sin(index * 0.45) * 10));
}

function shapeBars(step: Step, time: number, bed: Bed) {
  return Array.from({ length: BARS }, (_, index) => {
    const raw =
      step === "commercial"
        ? 28 + Math.abs(Math.sin(index * 1.7 + time / 70)) * 68
        : step === "hush" && bed === "silence"
          ? 6 + (index % 7 === 0 ? 3 : 0)
          : step === "hush" && bed === "rain"
            ? 14 + Math.abs(Math.sin(index * 2.2 + time / 90)) * 30
            : step === "hush"
              ? 18 + Math.abs(Math.sin(index * 0.55 + time / 220)) * 34
              : 22 + Math.sin(index * 0.7 + time / 180) * 14;
    return Math.round(raw);
  });
}

function createIllustration(bedRef: { current: Bed }) {
  let context: AudioContext | null = null;
  let live: AudioNode[] = [];

  function own<T extends AudioNode>(node: T) {
    live.push(node);
    return node;
  }

  function clear() {
    live.forEach((node) => {
      const stoppable = node as AudioNode & { stop?: () => void };
      if (typeof stoppable.stop === "function") {
        try {
          stoppable.stop();
        } catch {
          /* already stopped */
        }
      }
      node.disconnect();
    });
    live = [];
  }

  function play(step: Step) {
    const Ctx = window.AudioContext;
    if (!Ctx) return;
    if (!context || context.state === "closed") context = new Ctx();
    void context.resume();
    clear();
    const master = own(context.createGain());
    master.gain.value = 0.09;
    master.connect(context.destination);
    if (step === "show" || step === "back") tone(context, master, [196, 247], "sine");
    if (step === "commercial") tone(context, master, [440, 698], "square");
    if (step === "hush" && bedRef.current === "rain") noise(context, master);
    if (step === "hush" && bedRef.current === "song") tone(context, master, [262, 330, 392], "sine");
  }

  function tone(ctx: AudioContext, master: GainNode, frequencies: number[], type: OscillatorType) {
    frequencies.forEach((frequency) => {
      const osc = own(ctx.createOscillator());
      osc.type = type;
      osc.frequency.value = frequency;
      const gain = own(ctx.createGain());
      gain.gain.value = type === "square" ? 0.045 : 0.22;
      osc.connect(gain);
      gain.connect(master);
      osc.start();
    });
  }

  function noise(ctx: AudioContext, master: GainNode) {
    const length = ctx.sampleRate * 2;
    const buffer = ctx.createBuffer(1, length, ctx.sampleRate);
    const data = buffer.getChannelData(0);
    for (let index = 0; index < length; index += 1) data[index] = Math.random() * 2 - 1;
    const source = own(ctx.createBufferSource());
    source.buffer = buffer;
    source.loop = true;
    const filter = own(ctx.createBiquadFilter());
    filter.type = "lowpass";
    filter.frequency.value = 800;
    const gain = own(ctx.createGain());
    gain.gain.value = 0.4;
    source.connect(filter);
    filter.connect(gain);
    gain.connect(master);
    source.start();
  }

  function stop() {
    clear();
    if (context && context.state !== "closed") void context.close();
    context = null;
  }

  return { play, stop };
}
