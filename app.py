from flask import Flask, render_template
from main import run_pipeline

app = Flask(__name__)

@app.route("/")
def report():
    pdf_path = "clean_invoice.pdf"
    excel_path = "Stackbirds_Assignment.xlsx"

    data = run_pipeline(pdf_path, excel_path)

    return render_template("report.html", data=data)

if __name__ == "__main__":
    app.run(debug=True)