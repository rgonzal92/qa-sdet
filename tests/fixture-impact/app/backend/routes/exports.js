const express = require('express');
const { timingCsv } = require('../services/exportService');

const router = express.Router();

router.get('/api/exports/timing.csv', (req, res) => res.type('text/csv').send(timingCsv(req.query.agency)));

module.exports = router;
