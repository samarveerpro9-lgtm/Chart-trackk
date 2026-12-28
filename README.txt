STOCK GLASS

Run on Mac
  1. Unzip. Open Terminal, type "cd " , drag the StockGlass folder in, press Enter.
  2. Type: python3 server.py
  3. The app opens at http://localhost:8765  (keep Terminal open)
Next time you can double-click start.command (if macOS blocks it, use the steps above).
Windows: install Python, double-click start.bat.
Phone on the same Wi-Fi: python3 server.py --lan  and open the address it prints.
  (Anyone on that Wi-Fi can open it while it runs.)
Preview with fake data: python3 server.py --demo

Use your exact filter (needed if the app shows a yellow warning)
  1. Open your screener in Chrome, press Option+Command+I, open the Network tab.
  2. Press "Run Scan". Click the request named "process", then "Payload".
  3. Copy the scan_clause value (starts with "( {") into scan_clause.txt and save.
  4. Press Refresh in the app.
If you later edit the scanner on Chartink, update this file too (or empty it).

Live mode updates every 15, 30 or 60 seconds (menu next to Refresh). It is not
tick-by-tick; that needs a broker's data API.

Data: stock list from Chartink, chart history from Yahoo Finance. Either may be
delayed, and either site can change and break the app. Not trading advice.
