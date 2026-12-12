cd ~/LotusAgent
for b in eight-ads before-after equation one-studio; do
  echo "=== $b $(date +%T)"
  venv/bin/python lotus_ads.py ~/Desktop/"LOTUS Projects"/lotusalgebra/Ads/$b.json 2>&1 | grep -E "done|FAIL|Error|ISSUES|lint"
done
echo ALLDONE $(date +%T)
