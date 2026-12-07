export const SAMPLE_SCENARIOS = [
  {
    id: 'scenario_1',
    short_label: '1. Happy Path',
    title: 'Scenario 1 — Happy Path (India Corporate)',
    expected_decision: 'APPROVED',
    description:
      "Valid IN Corporate PAN ('C'), Maharashtra GSTIN (27), HDFC Bank suffix normalization (Pvt Ltd vs Private Limited), and active CA certificate.",
    form_data: {
      legal_entity_name: 'Kiran Precision Components Pvt Ltd',
      dba_trade_name: '',
      entity_constitution: 'Private Limited / Corp',
      country_code: 'IN',
      billing_state: 'Maharashtra',
      tax_id: 'AABCK1234F',
      secondary_tax_id: '27AABCK1234F1Z5',
      bank_account_holder: 'Kiran Precision Components Private Limited',
      account_number: '50200048192031',
      account_type: 'Current / Commercial',
      routing_code: 'HDFC0000240',
      contact_email: 'onboarding@kiranprecision.in',
      scenario_key: 'scenario_1',
    },
    files: {
      tax_document: 's1_gst_reg06.pdf',
      bank_document: 's1_hdfc_bank_letter.pdf',
      compliance_document: 's1_ca_turnover_cert.pdf',
    },
    files_meta: {
      tax_document: {
        filename: 's1_gst_reg06.pdf',
        url: '/api/fixtures/s1_gst_reg06.pdf',
      },
      bank_document: {
        filename: 's1_hdfc_bank_letter.pdf',
        url: '/api/fixtures/s1_hdfc_bank_letter.pdf',
      },
      compliance_document: {
        filename: 's1_ca_turnover_cert.pdf',
        url: '/api/fixtures/s1_ca_turnover_cert.pdf',
      },
    },
  },
  {
    id: 'scenario_2',
    short_label: '2. State GSTIN + Expired CA',
    title: 'Scenario 2 — State GSTIN Mismatch + Expired CA Cert',
    expected_decision: 'PENDING',
    description:
      'Vendor bids from Delhi (07) but submits Madhya Pradesh (23) GSTIN, alongside an expired FY 2024-25 CA turnover certificate.',
    form_data: {
      legal_entity_name: 'Apex Infra Solutions Pvt Ltd',
      dba_trade_name: '',
      entity_constitution: 'Private Limited / Corp',
      country_code: 'IN',
      billing_state: 'Delhi',
      tax_id: 'AABCA5678M',
      secondary_tax_id: '23AABCA5678M1Z2',
      bank_account_holder: 'Apex Infra Solutions Pvt Ltd',
      account_number: '50200077218944',
      account_type: 'Current / Commercial',
      routing_code: 'HDFC0000003',
      contact_email: 'finance@apexinfra.in',
      scenario_key: 'scenario_2',
    },
    files: {
      tax_document: 's2_mp_gst_reg06.pdf',
      bank_document: 's2_hdfc_bank_letter.pdf',
      compliance_document: 's2_expired_ca_cert.pdf',
    },
    files_meta: {
      tax_document: {
        filename: 's2_mp_gst_reg06.pdf',
        url: '/api/fixtures/s2_mp_gst_reg06.pdf',
      },
      bank_document: {
        filename: 's2_hdfc_bank_letter.pdf',
        url: '/api/fixtures/s2_hdfc_bank_letter.pdf',
      },
      compliance_document: {
        filename: 's2_expired_ca_cert.pdf',
        url: '/api/fixtures/s2_expired_ca_cert.pdf',
      },
    },
  },
  {
    id: 'scenario_3',
    short_label: '3. PAN Fraud + Bank Diversion',
    title: 'Scenario 3 — PAN Constitution Mismatch + Bank Diversion',
    expected_decision: 'REJECTED',
    description:
      "Private Limited company submits an Individual ('P') PAN and a bank verification letter belonging to an unrelated third-party beneficiary.",
    form_data: {
      legal_entity_name: 'Mehta Industrial Engineering Pvt Ltd',
      dba_trade_name: '',
      entity_constitution: 'Private Limited / Corp',
      country_code: 'IN',
      billing_state: 'Maharashtra',
      tax_id: 'ABCPM9102K',
      secondary_tax_id: '27ABCPM9102K1Z9',
      bank_account_holder: 'Mehta Industrial Engineering Pvt Ltd',
      account_number: '000405118823',
      account_type: 'Current / Commercial',
      routing_code: 'ICIC0000004',
      contact_email: 'accounts@mehtaindustrial.in',
      scenario_key: 'scenario_3',
    },
    files: {
      tax_document: 's3_tax_pan_gst.pdf',
      bank_document: 's3_icici_bank_diversion.pdf',
      compliance_document: null,
    },
    files_meta: {
      tax_document: {
        filename: 's3_tax_pan_gst.pdf',
        url: '/api/fixtures/s3_tax_pan_gst.pdf',
      },
      bank_document: {
        filename: 's3_icici_bank_diversion.pdf',
        url: '/api/fixtures/s3_icici_bank_diversion.pdf',
      },
      compliance_document: null,
    },
  },
  {
    id: 'scenario_4a',
    short_label: '4. Tax ID Issue + Wrong Doc',
    title: 'Scenario 4A — Cross-Border DE Tax Error + Wrong Attachment',
    expected_decision: 'PENDING',
    description:
      'German vendor enters a US EIN (92-4810293) instead of a German USt-IdNr (DE + 9 digits) and uploads a hosting invoice instead of bank proof.',
    form_data: {
      legal_entity_name: 'Nordic Cloud Systems GmbH',
      dba_trade_name: '',
      entity_constitution: 'Private Limited / Corp',
      country_code: 'DE',
      billing_state: 'Berlin',
      tax_id: '92-4810293',
      secondary_tax_id: '',
      bank_account_holder: 'Nordic Cloud Systems GmbH',
      account_number: 'DE89370400440532013000',
      account_type: 'Current / Commercial',
      routing_code: 'COBADEFFXXX',
      contact_email: 'billing@nordiccloud.de',
      scenario_key: 'scenario_4a',
    },
    files: {
      tax_document: 's4a_de_tax_doc.pdf',
      bank_document: 's4a_hosting_invoice.pdf',
      compliance_document: null,
    },
    files_meta: {
      tax_document: {
        filename: 's4a_de_tax_doc.pdf',
        url: '/api/fixtures/s4a_de_tax_doc.pdf',
      },
      bank_document: {
        filename: 's4a_hosting_invoice.pdf',
        url: '/api/fixtures/s4a_hosting_invoice.pdf',
      },
      compliance_document: null,
    },
  },
  {
    id: 'scenario_4b',
    short_label: '5. Trade Name vs. Legal Name',
    title: 'Scenario 4B — UK DBA Entity Resolution (Approved w/ Note)',
    expected_decision: 'APPROVED',
    description:
      "Vendor applies as 'NovaPay Logistics' (UK), HMRC VAT lists 'Meridian Freight Holdings Ltd (Trading As: NovaPay Logistics)' matching Barclays bank letter.",
    form_data: {
      legal_entity_name: 'NovaPay Logistics',
      dba_trade_name: 'NovaPay Logistics',
      entity_constitution: 'Private Limited / Corp',
      country_code: 'UK',
      billing_state: 'England',
      tax_id: 'GB987654321',
      secondary_tax_id: '',
      bank_account_holder: 'Meridian Freight Holdings Ltd',
      account_number: '20491822',
      account_type: 'Current / Commercial',
      routing_code: '20-45-12',
      contact_email: 'treasury@novapaylogistics.co.uk',
      scenario_key: 'scenario_4b',
    },
    files: {
      tax_document: 's4b_hmrc_vat_cert.pdf',
      bank_document: 's4b_barclays_bank_letter.pdf',
      compliance_document: null,
    },
    files_meta: {
      tax_document: {
        filename: 's4b_hmrc_vat_cert.pdf',
        url: '/api/fixtures/s4b_hmrc_vat_cert.pdf',
      },
      bank_document: {
        filename: 's4b_barclays_bank_letter.pdf',
        url: '/api/fixtures/s4b_barclays_bank_letter.pdf',
      },
      compliance_document: null,
    },
  },
]

export const DEFAULT_PRESET = SAMPLE_SCENARIOS[0]
