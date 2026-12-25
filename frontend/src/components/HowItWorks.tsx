const STEPS = [
  {
    number: "01",
    title: "Read your stack",
    text: "Infer skills from your public repos or use the skills you pick.",
  },
  {
    number: "02",
    title: "Discover repos",
    text: "Search GitHub for active projects in your area.",
  },
  {
    number: "03",
    title: "Check repo health",
    text: "Look at recent activity, the PR queue and contributor docs.",
  },
  {
    number: "04",
    title: "Rank issues",
    text: "Score repo fit and issue fit separately. Top matches get a PR plan.",
  },
];

export default function HowItWorks() {
  return (
    <section className="how notes" aria-label="How the scan works">
      <div className="section-head">
        <h2 className="notes-title">How the scan works</h2>
        <span className="section-meta">Field notes / 01 · 4 steps</span>
      </div>
      <div className="how-grid">
        {STEPS.map((step) => (
          <div key={step.number} className="how-tile step">
            <div className="num" aria-hidden="true">
              {step.number}
            </div>
            <b>{step.title}</b>
            <div className="muted step-text">{step.text}</div>
          </div>
        ))}
      </div>
      <p className="notes-foot">
        Deterministic health filters run in Python; ranking works with any OpenAI-compatible model. Swap models in Settings without touching code.
      </p>
    </section>
  );
}
