import pdfplumber
import pytesseract
import cv2
import re
import json
from PIL import Image
import pandas as pd


# text extraction

def extract_text_from_pdf(pdf_path):
    try:
        with pdfplumber.open(pdf_path) as pdf:
            text = ""
            for page in pdf.pages:
                page_text = page.extract_text()
                if page_text:
                    text += page_text + "\n"

        if text.strip():
            return text, "pdf_text"
        else:
            return None, None

    except Exception:
        return None, None
    

# ocf extraction

def extract_text_with_ocr(pdf_path):
    text = ""
    with pdfplumber.open(pdf_path) as pdf:
        for page in pdf.pages:
            image = page.to_image(resolution=300)
            pil_image = image.original

            open_cv_image = cv2.cvtColor(
                cv2.imread(pil_image.filename), cv2.COLOR_BGR2GRAY
            )

            ocr_text = pytesseract.image_to_string(open_cv_image)
            text += ocr_text + "\n"

    return text

# parsing logic

def parse_invoice_text(text, extraction_method):
    data = {
        "vendor_name": None,
        "invoice_number": None,
        "invoice_date": None,
        "terms": None,
        "line_items": [],
        "subtotal": None,
        "tax": None,
        "shipping": None,
        "total": None,
        "extraction_metadata": {
            "method": extraction_method
        }
    }

    # vendor
    vendor_match = re.search(r"Vendor:\s*(.*)", text)
    if not vendor_match:
        # fallback: first non-empty line before invoice #
        lines = [l.strip() for l in text.split("\n") if l.strip()]
        for line in lines:
            if "invoice" not in line.lower():
                data["vendor_name"] = line
                break
    else:
        data["vendor_name"] = vendor_match.group(1).strip()

    # invoice number
    inv_match = re.search(r"(Invoice\s*#|Inv\s*No):\s*(\S+)", text)
    if inv_match:
        data["invoice_number"] = inv_match.group(2)

    # date
    date_match = re.search(r"(Date|Date Issued|Event Date):\s*([\d\/\-]+)", text)
    if date_match:
        data["invoice_date"] = date_match.group(2)

    # terms
    terms_match = re.search(r"Terms:\s*(.*)", text)
    if terms_match:
        data["terms"] = terms_match.group(1).strip()

    # line items
    lines = text.split("\n")

    for line in lines:
        match = re.match(r"(.+?)\s+(\d+)\s+\$([\d\.]+)\s+\$([\d\.]+)", line)
        if match:
            description = match.group(1).strip()
            quantity = int(match.group(2))
            unit_price = float(match.group(3))
            line_total = float(match.group(4))

            data["line_items"].append({
                "description": description,
                "quantity": quantity,
                "unit_price": unit_price,
                "line_total": line_total
            })

    # subtotal
    subtotal_match = re.search(r"Subtotal:\s*\$([\d\.]+)", text)
    if subtotal_match:
        data["subtotal"] = float(subtotal_match.group(1))

    # tax
    tax_match = re.search(r"Tax:\s*\$([\d\.]+)", text)
    if tax_match:
        data["tax"] = float(tax_match.group(1))

    # shipping
    shipping_match = re.search(r"Shipping:\s*\$([\d\.]+)", text)
    if shipping_match:
        data["shipping"] = float(shipping_match.group(1))

    # total
    total_match = re.search(r"Total:\s*\$([\d\.]+)", text)
    if total_match:
        data["total"] = float(total_match.group(1))

    return data

def validate_totals(invoice_data):
    issues = []

    computed_subtotal = sum(
        item["line_total"] for item in invoice_data["line_items"]
    )

    if invoice_data["subtotal"] is not None:
        if abs(computed_subtotal - invoice_data["subtotal"]) > 0.01:
            issues.append("Subtotal mismatch")

    if (
        invoice_data["subtotal"] is not None
        and invoice_data["tax"] is not None
        and invoice_data["shipping"] is not None
        and invoice_data["total"] is not None
    ):
        computed_total = (
            invoice_data["subtotal"]
            + invoice_data["tax"]
            + invoice_data["shipping"]
        )

        if abs(computed_total - invoice_data["total"]) > 0.01:
            issues.append("Total mismatch")

    return issues


def extract_structured_invoice(pdf_path):
    text, method = extract_text_from_pdf(pdf_path)

    if not text:
        text = extract_text_with_ocr(pdf_path)
        method = "ocr"

    invoice_data = parse_invoice_text(text, method)

    validation_issues = validate_totals(invoice_data)

    return {
        "invoice_data": invoice_data,
        "validation_issues": validation_issues
    }

# contact rate table builder

def build_contract_rate_table(contracts_df):
    contracts_df["vendor_name_clean"] = contracts_df["vendor_name"].str.lower().str.strip()
    contracts_df["description_clean"] = contracts_df["line_item_description"].str.lower().str.strip()

    rate_table = (
        contracts_df
        .groupby(["vendor_name_clean", "description_clean"])["unit_price"]
        .median()
        .reset_index()
    )

    return rate_table

# vendor verification

def verify_vendor(invoice_vendor, vendors_df):
    invoice_vendor_clean = invoice_vendor.lower().strip()

    approved_vendors = vendors_df["vendor_name"].str.lower().str.strip()

    if invoice_vendor_clean in approved_vendors.values:
        return {
            "exists": True,
            "confidence": 1.0
        }

    return {
        "exists": False,
        "confidence": 0.0
    }

# line item comparison

def compare_line_items(invoice_data, rate_table, allowed_variance=0.02):
    results = []
    variance_detected = False

    vendor_clean = invoice_data["vendor_name"].lower().strip()

    for item in invoice_data["line_items"]:
        desc_clean = item["description"].lower().strip()
        invoice_price = item["unit_price"]

        contract_row = rate_table[
            (rate_table["vendor_name_clean"] == vendor_clean) &
            (rate_table["description_clean"] == desc_clean)
        ]

        if contract_row.empty:
            results.append({
                "description": item["description"],
                "status": "NO CONTRACT FOUND"
            })
            variance_detected = True
            continue

        contracted_price = float(contract_row["unit_price"].iloc[0])

        variance = (invoice_price - contracted_price) / contracted_price

        status = "OK"

        if abs(variance) > allowed_variance:
            status = "VARIANCE EXCEEDED"
            variance_detected = True

        results.append({
            "description": item["description"],
            "invoice_price": invoice_price,
            "contract_price": contracted_price,
            "variance_percent": round(variance * 100, 2),
            "status": status
        })

    return results, variance_detected

# decision engine

def decision_engine(vendor_result, line_item_results, validation_issues):
    reasons = []

    if not vendor_result["exists"]:
        reasons.append("Vendor not in Approved Vendor list")

    for item in line_item_results:
        if item["status"] != "OK":
            reasons.append(f"Issue with line item: {item['description']}")

    if validation_issues:
        reasons.extend(validation_issues)

    if reasons:
        return {
            "status": "FLAGGED",
            "vendor_match_confidence": vendor_result["confidence"],
            "variance_detected": any(
                item.get("status") == "VARIANCE EXCEEDED"
                for item in line_item_results
            ),
            "issues": reasons
        }

    return {
        "status": "APPROVED",
        "vendor_match_confidence": 1.0,
        "variance_detected": False,
        "issues": []
    }

def run_pipeline(pdf_path, excel_path):
    # invoice
    result = extract_structured_invoice(pdf_path)

    invoice_data = result["invoice_data"]
    validation_issues = result["validation_issues"]

    # excel data
    vendors_df = pd.read_excel(excel_path, sheet_name='Approved Vendors')
    contracts_df = pd.read_excel(excel_path, sheet_name='Extracted_LineItems_100')

    # buildng contract rate table
    rate_table = build_contract_rate_table(contracts_df)

    # vendor verification
    vendor_result = verify_vendor(
        invoice_data["vendor_name"],
        vendors_df
    )

    # line item comparison
    line_results, variance_flag = compare_line_items(
        invoice_data,
        rate_table,
        allowed_variance=0.02
    )

    # decision engine
    decision = decision_engine(
        vendor_result,
        line_results,
        validation_issues
    )

    final_output = {
        "status": decision["status"],
        "vendor_match_confidence": decision["vendor_match_confidence"],
        "variance_detected": decision["variance_detected"],
        "line_item_comparison": line_results,
        "issues": decision["issues"],
        "invoice_data": invoice_data,
        "validation_issues": validation_issues
    }

    return final_output

if __name__ == "__main__":
    output = run_pipeline(
        pdf_path="messy_invoice.pdf",
        excel_path="Stackbirds_Assignment.xlsx"
    )

    print(json.dumps(output, indent=2))