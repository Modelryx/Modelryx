import { useAssistant } from './AssistantProvider';
import { GUIDE_FOLLOW_UPS, GUIDE_SECTIONS, PART_NUMBER_PLACEHOLDER } from './guide';

/** "What can I ask?": example questions by where they work. Selecting one asks it. */
export function AssistantGuide() {
  const { busy, send, setView } = useAssistant();
  const ask = (question: string) => {
    setView('chat');
    void send(question);
  };
  return (
    <div className="assistant-body assistant-guide" aria-label="What can I ask?">
      <p className="assistant-empty">
        Ask Modelryx answers from the Modelryx data you can read. It is read-only: it never changes,
        releases or deletes records. Select a question to ask it.
      </p>
      {GUIDE_SECTIONS.map((section) => (
        <section key={section.title} aria-label={section.title}>
          <h3>{section.title}</h3>
          <div className="assistant-suggestions is-inline">
            {section.questions.map((question) =>
              question.includes(PART_NUMBER_PLACEHOLDER) ? (
                <p key={question} className="assistant-guide-example">
                  “{question}” <small>(use a real part number)</small>
                </p>
              ) : (
                <button type="button" key={question} disabled={busy} onClick={() => ask(question)}>
                  {question}
                </button>
              )
            )}
          </div>
        </section>
      ))}
      <section aria-label="Follow-up questions">
        <h3>Follow-up questions</h3>
        <p className="assistant-guide-example">
          After an answer, ask a short follow-up such as{' '}
          {GUIDE_FOLLOW_UPS.map((question) => `“${question}”`).join(', ')}.
        </p>
      </section>
      <p className="assistant-guide-example">
        <small>
          With an AI model connected by your administrator, you can also combine steps, for example
          “Find aluminum parts heavier than 2 kg and list the released assemblies that use them”.
          Check the linked evidence before engineering decisions.
        </small>
      </p>
    </div>
  );
}
