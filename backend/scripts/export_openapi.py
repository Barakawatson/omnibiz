"""Print the API's OpenAPI document (the frontend generates its typed client from it: npm run gen:api)."""
import json

from app.main import app

print(json.dumps(app.openapi()))
