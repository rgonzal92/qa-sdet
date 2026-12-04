const express = require('express');
const service = require('../services/permitService');

const router = express.Router();

router.get('/api/permits', (req, res) => res.json(service.list()));
router.get('/api/permits/:id', (req, res) => res.json(service.get(req.params.id) || null));
router.put('/api/permits/:id?', (req, res) => res.json(service.save({ ...req.body, id: req.params.id })));

module.exports = router;
