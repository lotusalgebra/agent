cd ~/LotusAgent
for t in ecommerce beverage restaurant jewellery cloudkitchen d2c; do
  echo "=== $t $(date +%T)"
  venv/bin/python lotus_ads.py ~/Desktop/"LOTUS Projects"/ads-templates/Ads/$t.json 2>&1 | grep -E "done|FAIL|Error|ISSUES|lint" 
done
echo ALLDONE $(date +%T)
