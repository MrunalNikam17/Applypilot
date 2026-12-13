/** @type {import('tailwindcss').Config} */
export default {
  content: ["./index.html", "./src/**/*.{ts,tsx}"],
  theme: {
    extend: {
      colors: {
        ink: "#172331",
        muted: "#657487",
        canvas: "#f4f7fa",
        brand: "#176b5b",
      },
    },
  },
  plugins: [],
};
