// Everything the home page says. Rewrite it for your product.

type Evidence = { label: string; value: string };
type Finding = { title: string; detail: string; evidence: Evidence[] };

export const home = {
  hero: {
    title: "Reports you can check, on live data",
    text: "Pick a source and get a short report in plain words. Findings show the numbers they came from, and you can ask questions about it.",
    example: {
      caption: "Example report",
      source: "Mumbai, India. Forecast from Open-Meteo, fetched 26 December 2026",
      findings: [
        {
          title: "No rain is expected all week",
          detail: "Every day from 26 December to 1 January shows a zero chance of rain.",
          evidence: [
            { label: "Highest chance of rain", value: "0 %" },
            { label: "Total rain", value: "0.0 mm" },
          ],
        },
        {
          title: "The last day is the hottest",
          detail: "Friday 1 January is forecast at 34.2 °C. It is also the furthest day ahead, so the least certain.",
          evidence: [
            { label: "High on 1 January", value: "34.2 °C" },
            { label: "Low on 1 January", value: "22.9 °C" },
          ],
        },
      ] satisfies Finding[],
    },
  },
  howItWorks: {
    title: "How it works",
    steps: [
      {
        title: "Choose what to look at",
        detail: "Pick a source and say what you want to know about, such as a city.",
      },
      {
        title: "Read the report",
        detail: "It takes up to a minute. You get a short summary and a few findings in plain words.",
      },
      {
        title: "Ask a question",
        detail: "Answers use the same data. When the data does not say, the answer tells you so.",
      },
    ],
  },
  followUp: {
    title: "Ask about what you read",
    text: "Follow-up answers are based on the facts in your report.",
    caption: "Example",
    question: "Which day is best for a trek?",
    answer:
      "29 December looks best. It is forecast as clear, with a high of 29.3 °C, a low of 19.0 °C and light wind of 13.4 km/h.",
  },
  plans: {
    title: "Plans",
    free: "Free",
    pro: "Pro",
    freeNote: "No card needed",
    cancel: "Cancel any time and keep Pro until the end of the period you paid for",
    limit: {
      reports: (count: number) => `${count} reports or questions a day`,
      uses: (count: number) => `${count} uses a day`,
    },
  },
  questions: {
    title: "Questions",
    items: [
      {
        question: "Can a report be wrong?",
        answer:
          "Yes. AI can misread data, and forecasts can be wrong. That is why findings show their numbers, and the full data is under every report.",
      },
      {
        question: "Where does the data come from?",
        answer:
          "From public sources. Each report names its source, links to it and shows when it was fetched.",
      },
      {
        question: "Who can see my reports?",
        answer:
          "Other users cannot. Whoever runs this app can, and the AI provider that writes a report receives its data and your questions.",
      },
    ],
  },
  closing: {
    title: "Make your first report",
  },
  plain: {
    sentence: "Create an account and manage your plan.",
  },
  actions: {
    signUp: "Create an account",
    logIn: "I already have an account",
  },
};
