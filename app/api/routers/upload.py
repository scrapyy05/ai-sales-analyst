from fastapi import APIRouter, Depends, UploadFile, File, HTTPException
from sqlalchemy.orm import Session
from sqlalchemy import text
import pandas as pd
from io import StringIO
from app.db.database import get_db
from app.api.dependencies import get_current_user
from app.models.user import User
from app.models.customer import Customer
from app.models.product import Product
from app.models.sale import Sale
from app.core.cache import query_cache

router = APIRouter(prefix="/upload", tags=["Data Upload"])

def _reset_table_data_and_ids(db: Session):
    """Wipes table records and resets primary key autoincrement ID sequences back to 1."""
    if db.bind.dialect.name == "postgresql":
        db.execute(text("TRUNCATE TABLE sales, products, customers RESTART IDENTITY CASCADE;"))
    else:
        db.query(Sale).delete(synchronize_session=False)
        db.query(Product).delete(synchronize_session=False)
        db.query(Customer).delete(synchronize_session=False)
        try:
            db.execute(text("DELETE FROM sqlite_sequence WHERE name IN ('sales', 'products', 'customers');"))
        except Exception:
            pass

def _decode_csv_contents(contents: bytes) -> str:
    """Decode raw CSV bytes trying UTF-8 (with BOM support) first, then Latin-1 fallback."""
    try:
        return contents.decode("utf-8-sig")
    except UnicodeDecodeError:
        return contents.decode("latin-1")


@router.post("/csv")
async def upload_csv(
    file: UploadFile = File(...),
    overwrite: bool = False,
    db: Session = Depends(get_db),
    current_user: User = Depends(get_current_user) # Only logged in users can upload data
):
    # 1. Validate file extension
    if not file.filename or not file.filename.lower().endswith('.csv'):
        raise HTTPException(status_code=400, detail="Only CSV files are allowed")
    
    # 2. Read the file into memory
    contents = await file.read()
    
    # 3. Parse with Pandas (supports UTF-8/BOM and Latin-1 encoded Excel CSVs)
    try:
        decoded_csv = _decode_csv_contents(contents)
        df = pd.read_csv(StringIO(decoded_csv))
    except Exception as e:
        raise HTTPException(status_code=400, detail=f"Error reading CSV: {str(e)}")

    # 4. Validate Columns
    required_cols = {'customer_name', 'customer_email', 'product_name', 'price', 'quantity'}
    if not required_cols.issubset(df.columns):
        raise HTTPException(status_code=400, detail=f"CSV must contain columns: {required_cols}")

    # If overwrite is True, clear existing sales records and reset ID sequences!
    if overwrite:
        try:
            _reset_table_data_and_ids(db)
            db.commit()
        except Exception as e:
            db.rollback()
            raise HTTPException(status_code=500, detail=f"Failed to overwrite existing sales: {str(e)}")

    if df.empty:
        return {"message": "Data successfully ingested", "records_inserted": 0, "overwritten": overwrite}

    if df[list(required_cols)].isna().any().any():
        raise HTTPException(status_code=400, detail="CSV contains empty values in required columns")

    # 5. Pre-fetch existing customers & products in 2 batch queries to avoid N+1 DB calls
    unique_emails = df['customer_email'].dropna().astype(str).unique().tolist()
    unique_products = df['product_name'].dropna().astype(str).unique().tolist()

    existing_customers = db.query(Customer).filter(Customer.email.in_(unique_emails)).all() if unique_emails else []
    customer_map = {c.email: c for c in existing_customers}

    existing_products = db.query(Product).filter(Product.name.in_(unique_products)).all() if unique_products else []
    product_map = {p.name: p for p in existing_products}

    new_customers = []
    new_products = []
    rows_data = df.to_dict(orient="records")

    try:
        # Prepare any missing Customers and Products in memory first
        for row in rows_data:
            email = str(row['customer_email'])
            if email not in customer_map:
                customer = Customer(name=str(row['customer_name']), email=email)
                customer_map[email] = customer
                new_customers.append(customer)

            product_name = str(row['product_name'])
            if product_name not in product_map:
                raw_category = row.get('category')
                category = str(raw_category) if pd.notna(raw_category) else 'General'
                product = Product(
                    name=product_name,
                    price=float(row['price']),
                    category=category
                )
                product_map[product_name] = product
                new_products.append(product)

        # Flush once to assign database primary key IDs without committing per row
        if new_customers:
            db.add_all(new_customers)
        if new_products:
            db.add_all(new_products)
        if new_customers or new_products:
            db.flush()

        # -- Log all Sales in a single batch --
        sales_to_insert = []
        for row in rows_data:
            customer = customer_map[str(row['customer_email'])]
            product = product_map[str(row['product_name'])]
            price = float(row['price'])
            quantity = int(row['quantity'])
            total_amount = price * quantity

            sales_to_insert.append(
                Sale(
                    user_id=current_user.id, # Logged against the user who uploaded the file!
                    customer_id=customer.id,
                    product_id=product.id,
                    quantity=quantity,
                    total_amount=total_amount
                )
            )

        db.add_all(sales_to_insert)
        # Commit all customers, products, and sales atomically at the very end
        db.commit()
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=400, detail=f"Failed to ingest CSV rows: {str(e)}")

    query_cache.clear() # ⚡ Wipes Redis cache clean because new CSV data arrived!
    
    return {"message": "Data successfully ingested", "records_inserted": len(sales_to_insert), "overwritten": overwrite}

@router.delete("/clear")
def clear_all_data(db: Session = Depends(get_db), current_user: User = Depends(get_current_user)):
    """Wipes all sales, products, and customer records from the database and resets ID sequences back to 1."""
    try:
        _reset_table_data_and_ids(db)
        db.commit()
        query_cache.clear()
        return {"message": "All sales, products, and customers have been cleared and ID sequences reset back to 1."}
    except Exception as e:
        db.rollback()
        raise HTTPException(status_code=500, detail=f"Database deletion failed: {str(e)}")



