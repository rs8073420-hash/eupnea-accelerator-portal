import presence_scoring_engine as pse

print("=== Running Gemini 4 Hydrogen Scoring Engine Verification ===")

# Test 1: Fake Intake Domain
res_fake = pse.score_platform_record({
    "name": "Newcastle Life Sciences Enterprise Scaleup Lab",
    "domain": "newcastle-lifesciences-intake-144.co.uk",
    "url": "https://newcastle-lifesciences-intake-144.co.uk"
})
print("1. Fake Intake Domain:", res_fake["score"], res_fake["tier"], res_fake["status"])
assert res_fake["score"] == 0
assert res_fake["tier"] == "rejected"
assert res_fake["status"] == "unqualified"
assert res_fake["engine"] == "Gemini-4-Hydrogen-Sovereign"

# Test 2: Unsuitable Platform
res_uns = pse.score_platform_record({
    "name": "VentureMatch",
    "domain": "venturematch.tech",
    "url": "https://venturematch.tech"
})
print("2. Unsuitable Platform (VentureMatch):", res_uns["score"], res_uns["tier"], res_uns["status"])
assert res_uns["score"] == 0
assert res_uns["tier"] == "rejected"
assert res_uns["status"] == "unqualified"

# Test 3: Perk Platform
res_perk = pse.score_platform_record({
    "name": "GitHub for Startups Accelerator Partner Program",
    "domain": "github.com",
    "url": "https://github.com",
    "category": "Global Venture & Accelerator Hubs"
})
print("3. Perk Platform (GitHub for Startups):", res_perk["score"], res_perk["tier"], res_perk["status"])
assert res_perk["score"] == 0
assert res_perk["tier"] == "cohort_perk"
assert res_perk["status"] == "perk_benefit"

# Test 4: Tier 1 Hub Benchmark (F6S)
res_f6s = pse.score_platform_record({
    "name": "F6S Accelerators & Startup Programs Directory",
    "domain": "f6s.com",
    "url": "https://www.f6s.com/programs"
})
print("4. Tier 1 Benchmark (F6S):", res_f6s["score"], res_f6s["tier"], res_f6s["status"], "hub=", res_f6s["is_registration_hub"])
assert res_f6s["score"] == 99
assert res_f6s["tier"] == "tier_1"
assert res_f6s["status"] == "in_review"
assert res_f6s["is_registration_hub"] == 1

# Test 5: High-Reach Discovery Hub (Crunchbase)
res_cb = pse.score_platform_record({
    "name": "Crunchbase Organizations & Accelerator Hub",
    "domain": "crunchbase.com",
    "url": "https://www.crunchbase.com/hub/accelerators"
})
print("5. Discovery Hub (Crunchbase):", res_cb["score"], res_cb["tier"], res_cb["status"], "hub=", res_cb["is_registration_hub"])
assert res_cb["score"] >= 90
assert res_cb["is_registration_hub"] == 1

# Test 6: Single-Entity Campus Guard (University .ac.uk cannot inflate into Tier 1 or Registration Hub)
res_uni = pse.score_platform_record({
    "name": "University of Glasgow Entrepreneurship Lab",
    "domain": "gla.ac.uk",
    "url": "https://www.gla.ac.uk/",
    "high_level_category": "Direct Startup Engagement & Intake",
})
print("6. Single-Campus Guard (gla.ac.uk):", res_uni["score"], res_uni["tier"], "hub=", res_uni["is_registration_hub"])
assert res_uni["tier"] != "tier_1"
assert res_uni["is_registration_hub"] == 0

# Test 7: PDF Brief Editable Criteria Compatibility
res_calc = pse.evaluate_platform_score({
    "real_directory": True,
    "clear_submit_path": True,
    "target_audience": True,
    "target_geography": True,
    "structured_fields": True,
    "established_directory": True
})
print("7. Standard Qualified Platform:", res_calc["score"], res_calc["is_qualified"], res_calc["classification"])
assert res_calc["score"] >= 70
assert res_calc["is_qualified"] is True

res_reject = pse.evaluate_platform_score({
    "real_directory": True,
    "blog_news": True
})
print("8. Hard Reject Platform (Blog):", res_reject["score"], res_reject["is_qualified"], res_reject["classification"])
assert res_reject["score"] == 0
assert res_reject["is_qualified"] is False

# Test 9: Strategic Benefit Classification (Hub Registration Pipeline vs Prospecting / Marketing / 1-to-1)
b_hub = pse.classify_platform_benefit({"name": "F6S", "domain": "f6s.com", "tier": "tier_1", "is_registration_hub": 1})
b_pros = pse.classify_platform_benefit({"name": "Beauhurst Connect", "domain": "beauhurst.com", "high_level_category": "Investor Match & Capital Networks"})
b_mkt = pse.classify_platform_benefit({"name": "TechCrunch UK", "domain": "techcrunch.com", "high_level_category": "Media, Press & Industry Publications"})
b_1to1 = pse.classify_platform_benefit({"name": "Cambridge Founders Club", "domain": "cambridge.ac.uk", "high_level_category": "Direct Startup Engagement & Intake"})
assert b_hub["primary_benefit"] == "Registration Pipeline Hub"
assert b_pros["primary_benefit"] == "Founder Prospecting Tool"
assert b_mkt["primary_benefit"] == "Marketing & Brand Reach"
assert b_1to1["primary_benefit"] == "Direct 1-to-1 Engagement"
print("9. Strategic Benefit Classification verified across all 4 categories!")

# Test 10: 5 Listing Method Classifications (how a programme can be listed)
lm_direct = pse.classify_listing_method({"name": "F6S", "domain": "f6s.com", "tier": "tier_1", "is_registration_hub": 1, "form_url": "https://f6s.com/programs", "form_link_ok": 1})
lm_email = pse.classify_listing_method({"name": "UK Tech News", "domain": "uktech.news", "high_level_category": "Media, Press & Industry Publications", "form_url": "", "form_link_ok": 0})
lm_partner = pse.classify_listing_method({"name": "Oxford Innovation Partnership", "domain": "ox.ac.uk", "high_level_category": "Investor Match & Capital Networks"})
lm_member = pse.classify_listing_method({"name": "Greater London Chamber", "domain": "londonchamber.co.uk", "high_level_category": "Regional Chambers & Business Networks"})
lm_curated = pse.classify_listing_method({"name": "Beauhurst UK Rankings", "domain": "beauhurst.com", "high_level_category": "UK Accelerator Review & Ranking Platforms"})
assert lm_direct == "Direct programme submission"
assert lm_email == "Email enquiry"
assert lm_partner == "Partnership opportunities"
assert lm_member == "Ecosystem/network membership"
assert lm_curated == "Manual or curated listing requests"
print("10. All 5 Listing Methods verified accurately!")

print("\nALL GEMINI 4 HYDROGEN SCORING ENGINE UNIT TESTS PASSED 100%!")
