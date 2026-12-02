"""Tests for reporting views and exports (Excel, Word, PDF, CSV)."""

import io
from io import BytesIO
from zipfile import ZipFile

from django.core.management import call_command
from rest_framework.test import APITestCase

from accounts.models import User


class ReportingExportTests(APITestCase):
    @classmethod
    def setUpTestData(cls):
        call_command("seed_demo", stdout=io.StringIO())

    def setUp(self):
        self.user = User.objects.get(username="hana")
        self.client.force_authenticate(user=self.user)

    def test_export_xlsx(self):
        response = self.client.get("/api/reports/export/?type=xlsx")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        )
        self.assertTrue(response["Content-Disposition"].endswith('.xlsx"'))
        with ZipFile(BytesIO(response.content)) as z:
            self.assertIn("[Content_Types].xml", z.namelist())

    def test_export_docx(self):
        response = self.client.get("/api/reports/export/?type=docx&lang=am")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        )
        self.assertTrue(response["Content-Disposition"].endswith('.docx"'))
        with ZipFile(BytesIO(response.content)) as z:
            self.assertIn("word/document.xml", z.namelist())
            doc_xml = z.read("word/document.xml").decode("utf-8")
            self.assertIn("የሩብ ዓመት ዕቅድ አፈፃፀም ሪፖርት", doc_xml)

    def test_export_pdf_html(self):
        response = self.client.get("/api/reports/export/?type=pdf&lang=am")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/html", response["Content-Type"])
        self.assertIn("የሩብ ዓመት ዕቅድ አፈፃፀም ሪፖርት", response.content.decode("utf-8"))

    def test_export_csv(self):
        response = self.client.get("/api/reports/export/?type=csv")
        self.assertEqual(response.status_code, 200)
        self.assertIn("text/csv", response["Content-Type"])

    def test_export_pptx(self):
        response = self.client.get("/api/reports/export/?type=pptx&lang=am")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(
            response["Content-Type"],
            "application/vnd.openxmlformats-officedocument.presentationml.presentation",
        )
        self.assertTrue(response["Content-Disposition"].endswith('.pptx"'))
        with ZipFile(BytesIO(response.content)) as z:
            names = z.namelist()
            self.assertIn("[Content_Types].xml", names)
            self.assertIn("ppt/presentation.xml", names)
            self.assertIn("ppt/slides/slide1.xml", names)
            slide1_xml = z.read("ppt/slides/slide1.xml").decode("utf-8")
            self.assertIn("የሩብ ዓመት ዕቅድ አፈፃፀም ሪፖርት", slide1_xml)
