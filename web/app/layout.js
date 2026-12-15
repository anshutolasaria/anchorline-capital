import "./globals.css";

export const metadata = {
  title: "Anchorline Capital — news-driven pilot",
  description:
    "A paper-trading pilot: every position opened because of a specific news event, "
    + "every rule checked in code before the order. No real money.",
};

export default function RootLayout({ children }) {
  return (
    <html lang="en">
      <body>
        <div className="paperbar">
          PAPER TRADING — NOT REAL MONEY. NOTHING HERE IS INVESTMENT ADVICE.
        </div>
        {children}
      </body>
    </html>
  );
}
