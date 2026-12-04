const express = require('express');
const settings = require('../services/settingsService');

const router = express.Router();

router.get('/api/agency-settings', (req, res) => res.json(settings.get(req.query.agency)));

router.put('/api/agency-settings', (req, res) => {
  if (req.get('X-Role') !== 'admin') return res.status(403).json({ error: 'Only an agency admin can change settings' });
  const label = req.body.patternLabel;
  if (!settings.LABEL_CHOICES.includes(label)) {
    return res.status(422).json({ error: `patternLabel must be one of ${settings.LABEL_CHOICES.join(', ')}` });
  }
  res.json(settings.set(req.query.agency, { patternLabel: label }));
});

module.exports = router;
