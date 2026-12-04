const express = require('express');
const timing = require('../services/timingService');

const router = express.Router();

router.get('/api/signals', (req, res) => res.json(timing.SIGNALS));
router.get('/api/schedule', (req, res) => res.json(timing.SCHEDULE));
router.get('/api/audit', (req, res) => res.json([{ when: '2026-11-30 08:12', who: 'admin', what: 'Signal I-101 renamed' }]));

module.exports = router;
