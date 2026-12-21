/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      fontFamily: {
        sans: [
          "Inter",
          "Noto Sans Devanagari",
          "Noto Sans Tamil",
          "system-ui",
          "-apple-system",
          "sans-serif",
        ],
        mono: [
          "JetBrains Mono",
          "ui-monospace",
          "SFMono-Regular",
          "Menlo",
          "monospace",
        ],
      },
      colors: {
        wa: {
          dark: "#075E54",
          teal: "#128C7E",
          green: "#25D366",
          bubble: "#DCF8C6",
          bg: "#ECE5DD",
          header: "#008069",
        },
      },
    },
  },
  plugins: [],
};
